# chat-closeout

Tracks a chat's local Kanban batch in a plugin-owned ledger. A settled batch can
produce a close-out brief on the next eligible chat turn. The optional backend
wake uses the same ledger and still requires a wake collaborator and delivery
evidence.

## Behavior

- The turn-end hook records current local Kanban cards using their board and
  task ID. New watchdog cards use core's local `session_id` association, which
  worker-created children can inherit.
- The pre-LLM hook reads the batch and checks delivered notices against the
  transcript. It uses a read-only store for compression lineage and holds that
  reader until the proof pass exits.
- The visibility check reads current core's local task inventory or its Aurora
  session task reader. Active subscriptions can back a promise to report later.
  The pinned core lacks the pre-final callback that runs these checks. Their
  logic is exercised directly.
- A verified human request can be relayed once while other cards work. A local
  status or block kind by itself carries no human request. Owner wake has no
  default producer of qualified execution observations on the pinned core.
- The watchdog uses local pending notification cursors and the current local
  task claim API. A live foreign run keeps its ownership. In Aurora mode the
  watchdog refuses local writes.
- Historical Board inventory and rehome files carry no authority. Legacy bare
  and remote-qualified ledger keys stay unresolved. Retirement does not
  acknowledge results, reassign tasks, or age out their entries. Workflow
  completion alone leaves artifact acceptance unspecified.

## Tests

- Turn stamping, replay and contention are covered by `tests/test_closeout.py`
  and `tests/test_hook_contention.py`.
- Visibility and promises are covered by `tests/test_turn_end_visibility.py`
  and `tests/test_backed_subscriptions.py`.
- Lineage and read-only proof lifetime are covered by
  `tests/test_lineage_readonly.py` and `tests/test_proof_pass.py`.
- Ask proof, delivery and retry are covered by `tests/test_ask_relay.py`,
  `tests/test_relay_retry.py` and `tests/test_quota_wall.py`.
- Local incident creation, claim fencing and retirement behavior are covered by
  `tests/test_closeout_card_origin.py`, `tests/test_watchdog_resolution.py`
  and `tests/test_retired_projections.py`.

Run the suite with `scripts/test-all --exact -k plugins/chat-closeout`.
The sidebar waiting calculation is available for local diagnostics. The current
core has no sidebar waiting-source registration for this plugin.
