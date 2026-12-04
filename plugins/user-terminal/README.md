# user-terminal

Runs a command in an owner-controlled terminal window, or forwards it through the
Desktop courier when the gateway has no screen. See [REMOTE.md](REMOTE.md) for the
courier protocol and [OPENER.md](OPENER.md) for local opener responsibility.

## Authorization and local data

Both local and remote tool handlers apply the default-deny `owner_refusal`
check before any job operation (including status, focus, Enter and withdrawal).
Desktop, CLI, TUI, API and local owner surfaces are accepted. The local handler
also preserves card-owned jobs for a `kanban` surface bound to
`HERMES_KANBAN_TASK` (or `HERMES_KANBAN_WORKER_TASK`); this exception never grants
remote Mac access. A card identity cannot override a messaging, cron, unknown or
mixed non-owner surface. Confirmation mode is unchanged and is not an
authorization boundary.

New job directories are created with mode 0700. Every initial job file, including
command, metadata and runner/watchdog scripts, is created exclusively with mode
0600. Scripts are invoked through their interpreter, not executed directly. Later
runtime output remains inside the private job directory. This does not repair
permissions of pre-existing jobs or redact command output.

Outbox take-back uses this plugin's own atomic rename-and-unlink implementation.
It does not import or execute `session-mentions/relay_files.py`; the wire protocol
and courier claim-versus-cancel behavior are unchanged.

## Public CP structural setup

CP-owned setup uses only the public profile-bound completion repository. It
requires `structural_ask_requests_v1`, the persistent store UUID and all snapshot,
attachment/transfer and terminal reconciliation capabilities before create.
The private job directory freezes a deterministic request key, original payload
JSON bytes, scope, worker and expected card revision before the first POST. It
never persists the originating lease token. Server-generated hold/ask IDs are
accepted only as the exact public witness, not inferred from prose or inventory.

A lost create response leaves setup pending, not an execution authorization.
Resume that exact job ID: a fresh public request-key read recovers the committed
witness even after origin settlement or a process restart. A qualified absence
requires the actual current origin lease before create; unknown legacy attempts,
contradictory payloads/scopes and already-final unbound jobs refuse. Historical
readback alone cannot open a window: live supervision and typed enrollment remain
mandatory. The original JSON bytes and expected revision are never regenerated
for replay.

A failure after create but before enrollment records cancellation intent and calls
exact-witness nonexecuting compensation. The server fences changed payloads,
revisions, successor runs and existing enrollment. Conflicts/outages remain
pending for exact readback/retry, never broad hold clearing. Successful cancellation
is read back, leaves the card blocked and creates no execution/completion receipt.
Confirmed typed enrollment retains the existing terminal result flow.

Bare-Python helpers require already-provided dependencies and an explicit core
installation pin. Linux authenticated disposable CP/PostgreSQL tests do not prove
native Mac opener/UI behavior. Retained original tests and the public-boundary
audit remain qualification gates, not waived by this implementation.

## Tests

From the repository root, run the complete suite and repository guards:

```sh
scripts/test-all -k user-terminal
# Public CI parity, without Hermes core:
scripts/test-all --no-core -k user-terminal
```

Use an isolated HOME/HERMES_HOME for fixtures; `--hermes-core PATH` selects an
installed core explicitly. Linux skips tests requiring the macOS `script` syntax.
`tests/test_source_review_boundaries.py` covers default-deny local operations,
accepted owner surfaces, private modes under multiple umasks and a hostile sibling
module that must never execute during take-back.
