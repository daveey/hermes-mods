# Deduplicating card↔chat links ("one session per card")

Use when the user wants each open card linked from only one chat.

## Where links come from
`task_chat_links` (board `kanban.db`) is a projection the sync loop's `reconcile` rebuilds; never edit it.
- `shepherd` rows come from `kanban_notify_subs` (`platform` `tui` = `<session>`, `hub` = `<gw>/<profile>/<session>`).
  Removing every sub for that chat on that card (tui, hub and any `local` notify+wake row) releases the link on the
  next reconcile pass (~1 min).
- `created` rows come from `tasks.session_id` / `creator_chats_resolved` events. Unsubscribing does NOT release them;
  a card with two creator chats stays doubled. Report those instead of editing the DB.

## Procedure
1. Read open cards' unreleased links joined with `state.db` `sessions` (read-only `file:...?mode=ro`). Count distinct
   **session ids**, not (gateway, profile, session): the same chat appears as `chat_profile` NULL and `'default'`, and as
   `hub` and `hub-ec2`, which inflates the duplicate count. Ignore archived sessions (invisible in the sidebar).
2. Keeper per card: a creator chat first, a human chat over `kanban_owner_*`, then the most recent `last_activity_at`.
3. Back up the exact `kanban_notify_subs` rows you'll remove to `~/.hermes/session-manager/` (scratch is pruned in 24h).
4. Remove in one process with the CLI's own function: `kbn.remove_notify_sub(conn, task_id=, platform=, chat_id=,
   thread_id="")` from `hermes_cli.kanban` (`K.kbn`) inside `kanban_db_connect.connect_closing()`, run via
   `~/.hermes/bin/hermes-core-python` from `~/.hermes/hermes-agent`. The `hermes kanban notify-unsubscribe` CLI costs
   ~13 s per call (startup), so 100+ removals take half an hour; in-process takes ~30 s.
5. Wait ~60–90 s, recount, and diff the leftovers against your backup by `created_at` (a newer row = re-added).

## Producers that re-add duplicates (say so; don't loop removing)
- `kanban_comment` subscribes the commenting chat, so a card under live discussion regains shepherds within minutes.
  Unsubscribe your own chat after any comment you post during the cleanup.
- Stuck-card escalation (`stranded_park_escalated`) subscribes the standing triage chat as `shepherd` each time.
- Origin restore re-adds a `reason: origin` sub for a creator chat you unsubscribed.
A lasting "one chat per card" rule is a Hermes core change (notify the owner instead of subscribing); propose it, and
record the producer as a HERMES-NOTE on the open card for that area.
