# user-terminal

The pre_tool_call ask-command guard refuses structured Kanban/Inbox/action_request command handoffs and routes them to run_in_user_terminal; decisions and GUI-only steps pass. Regression coverage: tests/test_ask_command_guard.py.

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

## Public interactive runtime

Interactive launches require the named `hermes_cli.plugin_runtime` exports
`interactive_launch_env`, `interactive_launch_argv`, and `poll_tool_control`
(Core PR5401). Missing capability or an unbound/unsupported control invocation
refuses explicitly; there is no private interrupt or identity-scrub fallback.
Sender environments and destination argv both use the public scrub, so credentials
held only by a pre-existing terminal/cmux server are removed too. A watchdog may
retain its explicitly allowed observer credentials in its own environment; that
capability must never enter the product command environment.

Control polling is for a bound synchronous tool invocation. A Stop interrupts the
wait, not the job: it does not withdraw, kill, clear a hold or synthesize a final
result. Yield hands back a pending job and adds resume guidance. Stop persists and
wins; a consumed yield during a non-yieldable courier start is retained only for
that handler call, until the remote job identity is known. The bounded REST/courier
status observer has no tool invocation and deliberately does not poll control.
Lifetime reconciliation and start/final gates remain active on that path.

Required invariant: no private authority or unsupported fallback may substitute
for public runtime custody. Suggested mechanism: use the three named helpers and
exercise the registry-bound consumer tests. These helpers are not authorization,
a sandbox or permission to bypass existing placement/approval/spend checks.

Routed completion requires the supported `hermes_cli.plugin_completions` API
(Core PR5409, public revision `30c675674c5e540d65977b8f8a44bd5c303f1c08`).
The producer calls `read_routed_completion` and `admit_routed_completion` with
its exact profile home, session ID, stable producer ID and frozen text. Core owns
routing, current authorization, cold recovery and durable FIFO receipts. A timeout
is uncertain, never permission to mint a new identity. Transient and blocked
refusals retain the outbox with the existing backoff; `missing` is terminal only
when a qualified profile-store read proves absence. The reconciler does not inspect
private gateway/TUI publication state. It sweeps normally and lets the public
capability refuse unavailable owners. Managed-worker lifecycle exclusions remain.
Inline completion continues through the separate public typed repository; no
viewer adoption, second ledger or scheduling-boolean fallback is introduced.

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

`tests/test_plugin_runtime.py` exercises actual synchronous registry dispatch,
Stop/yield conservation, unbound refusal, observer-only waiting, environment
separation and all three captured transport payloads against destination-only
contamination. It executes only a benign disposable environment probe, not a
product command or native window. `tests/test_structural_enrollment.py` observes
frozen request-before-POST, committed server witness-before-local-save, exact cold
recovery, and no duplicate hold; the old private exit-envelope observer is retired.
`tests/test_structural_preflight.py` injects public wire/capability unavailability
rather than assuming the implemented contract is always absent.

Direct-handler unit fixtures inject control observation because they do not enter
the runtime registry. Without core, transport unit fixtures use identity argv/env
collaborators and do not prove scrubbing; the seven existing scrub test cases and
the new real-runtime cases explicitly require core. Missing-core refusal remains
an executing no-core test. These fixtures do not install a runtime fallback,
replace core modules or qualify native Mac behavior. The full public-import audit
must still be reported, including inherited completion/board-reader findings.
