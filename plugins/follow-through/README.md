# follow-through

Deferred "when card X finishes, do Y" deliveries actually happen, once, and are reported honestly.

## Why

A coordinator chat was told "when the Mac installer is ready, send it to her on WhatsApp". It spawned the builder
card, told it *not* to send ("the parent session sends it") and kept the delivery in chat memory. The builder
finished with "invite minted but NOT sent", and nothing sent it until the user asked twice. Causes found:

1. The completion notice never reached the chat: the chat was open in two backends, the non-owning one claimed the
   notice and then had its turn refused (`SESSION_NOT_OWNED`), dropping it. Fixed in core (see
   `core/` docs, "kanban notice refusal rewind").
2. The obligation lived only in conversation context. After compaction, the summary still listed it, but under a
   preamble saying not to act on summarized requests.
3. Asked "did you send her a link?", the model admitted the miss without doing it.
4. After finally sending, the readback was empty; that must be reported as "sent, not verified".

## What it does

| Hook | Behavior |
|---|---|
| `transform_tool_result` on `kanban_create` / `kanban_comment` | When a card body or comment records that the **parent** will deliver something ("do NOT send it yourself", "the parent session sends it"), appends a steer to schedule it now as a dependent card: `parents=[X]`, `idempotency_key='followup:<X>:<action>'`, with the no-duplicate + verification protocol. The dispatcher runs that card by itself when X completes, even if the chat never sees the notice. A JSON-object result gets the steer in a `follow_through` field so it stays valid JSON for machine readers (cron consumers that `json.loads` the tool result); plain-text results keep the prose append. |
| `pre_llm_call` (conditional, no tokens otherwise) | For completed cards this chat is subscribed to whose handoff is explicitly undelivered ("minted but NOT sent") or whose completion notice never reached the chat (counted only when the chat was subscribed before the card completed — a chat that subscribes later, e.g. by commenting on the done card, is never sent one — and not while the notice is still in flight to the chat: claimed for it but not yet acked because its turn is still running, within core's 15-min stuck-claim bound, or waiting in the chat's FIFO as a queued `session_admissions` row (a Kanban wake, often a batch later wakes folded into) whose payload carries the notice text or names the card as `completed` in `kanban_cards`; cancelled folded rows alone don't count, and a state.db without that table falls back to the other checks; either delivery text counts as reached: the `✔ … Kanban <id> done` notice line or a notify+wake subscription's wake leg, `[kanban] Task <id> completed.`), and that have no `followup:` card and no `follow-through: SENT` marker comment: injects the handoff plus the recorded instruction (quoted from the card body/comments; capability links redacted) and a do-it-now protocol. Throttled per chat+card (30 min, max 6, on disk). |
| `pre_llm_call` on a missed-action question ("did you send…?", "how am I supposed to…") | Injects: do the still-authorized action now, verify, then answer. An admission alone is not an answer. Bypasses the throttle. |
| `transform_tool_result` on messaging readback tools | After a successful `*send_message`/`send_file`, an empty `list_messages`/`get_chat` readback gets "delivery NOT verified; don't resend because of this alone". |

It never sends anything and never widens what was authorized: the reminder quotes the instruction that was
recorded on the card and tells the agent to ask when none was recorded.

Quoted examples/test strings under Tests or Acceptance headings (or on explicitly labelled example lines) are
not kept delivery instructions. Plain-prose parent delivery instructions still count, including on a card with a
superseded summary. Bare "not delivered" about a software fix is not a message-delivery obligation.

An explicit replacement/successor owner found on any readable board suppresses only the summary-derived delivery
reminder. A superseded handoff naming a missing owner stays visible as an ownership-verification reminder, not an
instruction to send. Neither case suppresses a genuinely missed completion notice or a kept delivery instruction.

Convention: whoever performs a deferred delivery records
`kanban_comment(task_id=<X>, body='follow-through: SENT via <channel> at <time>; delivery verified|not verified')`.
That marker is the retry/duplicate guard and clears the reminder (`DELIVERED`, `DONE`, `CANCELLED` also count).

## Aurora scan limits

In Aurora-primary mode, a turn shares one lineage-message window and one queued-admission read per
routing key across every candidate. Age, linkage and existing follow-up filters run before detail reads.
The scan starts a two-second cooperative deadline before session discovery, passes the remaining timeout
to each HTTP request, and starts at most 24 requests / 12 card-detail reads. Socket timeouts bound blocking
I/O, not a hard real-time wall-clock guarantee (a trickling response may outlast its socket timeout).

A full latest-500 message window proves a missed notice only if it reaches the card's completion time;
otherwise absence is unknown, not missed. Failed/malformed reads and saturated admissions also leave
notice delivery unknown. Explicit undelivered handoffs still work independently of the message window.
The current cards API exposes no pagination. A 500-row board inventory is therefore treated as unknown
and produces no reminders: an omitted follow-up/successor could suppress them. This intentionally trades
recall on large boards for no false reminders; it does not claim to enumerate the entire board. A future
paginated cards endpoint can restore recall without weakening the suppression checks.

Fake-client regressions cover shared call/detail limits, cheap follow-up suppression, old notices outside
the message window, complete-window absence, malformed responses, saturated inventories and deadline
exhaustion. Existing SQLite behavior is unchanged.

## Tests

```
cd plugins/follow-through && uv run -q --with pytest python -m pytest -q -p no:cacheprovider tests
```

Fakes only (throwaway SQLite boards/state.db built from `tests/kanban_schema.sql`, fake WhatsApp results); nothing
is sent.
