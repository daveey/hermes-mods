# Chat isn't taking the user's messages

The Session repair scanner can't see this one. The cause is in the Desktop-to-hub transport, the client, or a turn
that never ended. It is not in card state, so skip the scanner and go straight to the logs.

0. If the chat shows "Hermes is busy in this chat … Nothing was sent", "1 Queued" or "Result unavailable", start
   with the gateway ledger, not the transport. grep the session id in `~/.hermes/logs/agent.log` for
   `Refusing legacy turn for <sid>: canonical ledger holds started|queued work` and
   `owner_forward: forwarded Desktop prompt`, then read the ledger read-only:
   `~/.hermes/bin/hermes-core-python -c "import sqlite3; c=sqlite3.connect('file:$HOME/.hermes/state.db?mode=ro',uri=True); print(c.execute(\"select seq,status,substr(payload_json,1,80) from session_admissions where target_session_id='<sid>'\").fetchall())"`
   (plain `sqlite3` is blocked on live DBs). A `started` row followed by `queued` rows means the user's messages
   were received and are waiting behind a turn. The "Nothing was sent" banner is wrong in that case, and pressing
   Retry queues another copy.
   - The `[<sid>]` lines in agent.log show the turn's last API call or tool. If they stop with no `Turn ended`,
     take a stack sample of the owning gateway pid (the `kanban notices: chat <sid> goes to gateway pid N` line):
     `sudo -n "$(command -v py-spy)" dump --nonblocking --pid N > <scratch>/f`. If it fails with "Bad address",
     run it again. `wait_for_response (tools/clarify_gateway.py)` means the turn is waiting on a clarify question
     the user never saw. That happens to turns started by `cross_session send`, which run on the gateway, not the
     Desktop backend. With `agent.clarify_timeout: 0` it never ends on its own.
   - Fix: interrupt the turn yourself over the gateway RPC instead of asking the user to press Stop. Run this with
     core's venv python on the hub:
     ```python
     from hermes_cli.gateway_connection import GatewayConnection
     c = GatewayConnection.shared(); s = c.call("session.resume", session_id=SID, timeout=20)
     c.call("session.interrupt", session_id=SID, execution_generation=s["execution_generation"], timeout=20)
     ```
     Verify: agent.log shows `tool clarify completed (Ns)` and then a new `conversation turn:` for the first queued
     message. The admission row moves `started` → `terminal`.
1. Check whether the message reached the hub. In the hub's `~/.hermes/logs/gateway.log`, grep
   `tui prompt accepted ... agent_session_id=<session id>` and the `tui turn finished` lines around it. If there is a
   gap between the last turn finishing and the user's prompt being accepted, the message was held on the client side.
2. Find out why. Read the Mac's Desktop log over `tailnet_exec host=mbp`. It lives at `~/.hermes/logs/desktop.log`,
   not under `~/Library/Logs`. In the gap window, grep for `Timed out connecting to Hermes backend`, 503s
   (`sessions projection unavailable`, `facts_unavailable`), `silent-turn ... request_failed`, and
   `Chat is not owned by this runtime; reconnect and retry`. The last one means the client kept a ui_session the
   backend no longer owned, and it does not reconnect on its own. Log times are in PST.
3. Check the current state. If the session's newest messages show a turn running now, the message got through and
   no chat repair is needed. When a MBP-to-hub transport card is already open, add the evidence there as a comment.
   Reopening the chat gets it a fresh runtime if it is still stuck.
