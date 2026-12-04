# Local CP terminal flow: engineering qualification

Current limitation: new structural CP asks refuse BEFORE hold creation because
the public core has no idempotent creation / exact request-witness recovery /
witness-scoped nonexecuting compensation contract. See README.md. Descriptions
below of the earlier private-dispatch experiment and its positive flow tests
are engineering history, NOT a qualified current handler path. Those positive
tests remain unchanged and may fail; safe refusal is not behavior parity. Native
Mac qualification belongs to the parent integration owner, not this Linux gate.


This is local source, not deployment or publication approval. Remote CP courier
creation still refuses. Native signed-macOS execution and independent final
source review remain unqualified; passing portable tests do not waive them.

## Behavior

- An authorized local command-tool invocation captures the exact card, origin
  run, session, profile home/name and CP store UUID through public typed reads.
  Its worker lease is used only for authenticated current-run attachment and the
  actual public structural ask call. Attachment and snapshots are custody and
  observation, not independent shell execution authority.
- The actual `tool_ask_human` creates a `user_terminal` ask and physical hold with
  explicit context.job_id. The exact response is durably recorded before the
  blocked worker exit envelope. An unknown response refuses duplicate creation;
  there is no hold scan, prose matching, retroactive final binding or viewer
  auto-registration.
- Command dispatch waits for the originating run to end and the current run to
  become explicit null. A fresh coherent cut indexes only the recorded hold/ask
  IDs. Enrollment uses the existing immutable attempt journal, server CAS and
  exact typed binding readback. Transient enrollment loss replays the same intent;
  a new pending first-known-noncommit CAS may refresh only the existing allowed
  fences. No broad authority exception establishes noncommit.
- A detached supervisor receives only scoped observation/completion API config
  through an anonymous pipe. Worker lease/run identity never travels to disk,
  argv, launchd plist or terminal descendants. The supervisor sets the recorded
  profile home and reads actual current-core typed snapshots.
- A private Unix socket gives positive replies only after a fresh exact-scope
  lifetime check and confirmed enrollment. Immutable staged command, cwd, owner,
  runner and helper bytes bind the request. Same-UID filesystem custody is a
  cooperative boundary, not an OS sandbox against hostile same-UID code.
- Both signed and direct opener entrypoints check this live supervisor. The
  generated runner scrubs its environment unconditionally, checks before
  advertising a window, immediately before the existing atomic start gate, and
  inside the command group after recording its PID/start-time identity and
  checking the final gate. A separate guard fails closed on supervisor loss.
  Revocation uses the existing exact recorded process-group withdrawal path.
- One supervisor owns the opener attempt, consent retry and regular existing
  watchdog checks. The original start/final gates, result payload freeze,
  authenticated receipt readback and bounded completion retries remain in force.
  Raw create_job remains refusal-only; deleting its marker cannot authorize it.

## Tests

`test_structural_enrollment.py` uses authenticated disposable CP/PostgreSQL for
actual public structural asks, witness-before-exit-envelope, exact enrollment,
unknown-response refusal and foreign/final/closed negative controls.

`test_cp_supervision.py` covers real private IPC, helper subprocess refusal,
identity mutation, foreign/incomplete typed observations, lifetime withdrawal,
supervisor outage and recorded disposable process-group termination. Its typed
observation policy inputs are not claims of CP start authority.

`test_cp_flow.py` exercises the actual handler's structural ask and detached
supervisor, pending-origin refusal, actual controller deferred enrollment, a
benign isolated direct runner, single-start behavior and actual typed final
receipt replay/release in disposable CP/PostgreSQL. The controller-positive test
replaces only the OS window-opening seam with a direct subprocess runner, not
persistence or CP authority. It does not prove launchd/TCC/UI behavior.

## Remaining qualification

- Full native signed macOS opener/runner success, duplicate-window interleavings,
  supervisor/CP outage during an enrolled running command, late newer-run/expiry
  withdrawal through that whole path, and secret absence in actual native
  descendants need end-to-end qualification.
- A dead supervisor is not automatically replaced by a cold file reader. Existing
  files never silently become a new execution authorization. Authenticated
  resume/recovery semantics require additional review and tests.
- Remote CP courier commands remain explicitly refused; local attachment does
  not constitute a transportable remote start credential.
- Independent exact-head review is still required. Two bounded implementation
  children exhausted this run's delegate limit; the third review request was
  refused by the runtime. Their implementation summaries are not approval.

The disposable PostgreSQL fixture explicitly selects UTF8 even with --no-locale;
SQL_ASCII cannot store the real public structural tool's Unicode question. The
original SQL_ASCII failure is retained in evidence, not attributed to authority
or hidden with an ASCII-only ask.
