# Left-pane sidebar: what core owns

The left session list is core Desktop, not hermes-mods `desktop-plugins`. Read the installed source at `~/.hermes/hermes-agent/apps/desktop/src` rather than hunting for a checkout.

## Blocked section vs red stripe

The **Blocked** sidebar section and the red row stripe have different inputs and owners. The section is `apps/desktop/src/plugins/kanban/blocked-section.tsx` (`fetchBlockedTasks` in `api.ts`). It lists every blocked card on every gateway and board, grouped by `managing_session_id` (the latest `tui` notify subscriber), else by the card's `session_id`, titled via `/session-labels` on the backend's own profile. Trace the installed stripe selector before attributing red to `kanban_blocked`: canonical-envelope consumers paint `outcome.status.presentation.stripe`, independently of the Blocked section and card counts. When the section shows a card but no row is red, check the card's owner session on its home gateway (`home_gateway`; the local replica can be empty, so read the owner's DB through `tailnet_exec`). Cards created by background profiles have sessions the user's chats never show.

## Listing every red session and why

Read the stored canonical stripe instead of probing sessions one by one or reading `logs/desktop-stripe.jsonl` (that log holds only rows the Desktop happened to report, so it misses most red sessions):

1. Do one read-only query over `~/.hermes/state.db` using `~/.hermes/bin/hermes-core-python`. The system `sqlite3` is refused on live DBs. Select sessions where `json_extract(outcome_json,'$.status.presentation.stripe')` is `stuck`. Exclude rows that are archived, hidden or muted. Muted rows carry stripe `blocked`, reason `muted`, and do not show as red.
2. Group the rows by `presentation.reason_codes`:
   - `human_ask`: an open ask to the user.
   - `triage_overdue` together with `linked_work_open`, `linked_work_retained`, `linked_status_unknown` or `own_turn_active`: a linked card has been in triage more than 10 min.
3. Find what each row waits on with `hermes sessions outcome <sid> --json`. The top-level keys are `session_id`, `outcome`, `desktop_stripe` and `desktop_surfaces`, so read `outcome.items[]` and `outcome.on[]`, not top-level keys (those read as null). `outcome.status.presentation` holds stripe and reason_codes, and `desktop_surfaces` shows what each surface last painted. `outcome.items[]` are the asks, each with a `question` and a `card_id`, and it is absent when there is no ask. `outcome.on[]` are the cards, each with a `state` (`triage_overdue`, `retained` plus `retained_stop.reason`) and a `waiting_on`. Each call takes seconds, so loop over all the red sessions in one background job that writes JSON to the scratch dir.
4. Cross-check the triage cards against `hermes kanban lanes held --json`. Most triage-overdue rows that have no ask are automation cards held at the lane gate. Clear those through the `lanes` skill's held-backlog procedure, not by asking the user.
5. Report the cards that turn several sessions red at once, such as one release that blocks three chats. Clearing one of those cards clears every session it blocks.

## Red sidebar but missing panel

1. Compare the exact owner-qualified session's persisted status with its entry in the serving panel feed before issuing one outcome command per session. Select only identity, revision, reason codes, computed time, input errors and section counts; dumping complete outcomes or task details hides the relevant evidence in spillover.
2. Inspect the feed's serialization before parsing it. For the line-oriented snapshot format, parse the first line as metadata and the second as the snapshot, then unwrap `snapshot['bundles'][session]['bundle']`. Whole-file `json.loads` fails with `Extra data` because these are separate JSON records. Match the feed owner to the serving process; an unrelated or retired feed is not the focused chat's input.
3. Trace renderer gates separately from backend classification. A canonical red header can coexist with a panel-local freshness check that neutralizes it or an empty-section check that hides the frame. Shared status fields do not prove shared publication, revision or freshness semantics. An absent feed entry proves neither no ask nor a renderer defect; check watch membership and frontend state.
4. Check what parity tests actually mount. Row/dot/tab agreement does not cover the mods panel; reproduce the mismatch through the actual panel renderer alongside the sidebar, including stale and empty-model cases. Keep source-path evidence separate from native proof: a screenshot of New session cannot establish what an affected chat painted.

## Historical timers and current ask authority

Retained sidebar clocks are historical display evidence, not current ask authority: unknown/expired card observations must not paint a formerly blocked timer red or announce Needs you. Preserve running sky and deploy purple category history with explicit unknown/last-confirmed labeling; do not neutralize every non-waiting timer to suppress stale blocked red. Keep per-category uncertainty separate: an unknown deploy watch must neither grey nor dim a separate fresh human ask. Inventory complete mounted timer consumers before editing, then test mixed running/deploy/blocked rows under explicit unknown, expired observation, retained remount and local tick expiry; count/continuity assertions alone miss category-color regressions. Assert computed CSS where the test DOM supports it (Tailwind OKLCH is not implemented by all jsdom versions), actual utility classes, text and aria labels. Keep non-deploy wait admission/retention policy separate from this presentation contract.

## Row squares, ETA readout, Background counts

`apps/desktop/src/app/chat/sidebar/session-row-card-squares.tsx`: `COLOURS`, `sessionCardColours` (per-category counts from `kanban_*` session fields), `trailingColours` (flat rows drop blue and grey), `BackgroundCardSquares`, `SessionRowEtaReadout` (replaces squares only when the stripe is `external` and a card has a live `eta`; coloured sky-400).

- A wait category with no square of its own is counted as blue/grey and therefore vanishes from flat rows; with a stale/unknown source there is no ETA either, so the row shows nothing while the panel still draws the colour.
- Wait colours added in the mods panel/session-tasks chips (light-blue delivery, purple deploy) are not automatically in core. A new wait colour is finished only when core's squares, ETA readout and Background aggregate carry it too, including the stale/no-ETA last-known case. File that as a core card landed via `hermes-core-wt ship`.
