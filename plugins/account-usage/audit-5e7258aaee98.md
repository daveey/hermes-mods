# Execution compatibility audit: core 5e7258aaee98

Target: public core `5e7258aaee98b32b3bd6b37105b0d34ce012ed9d`.
Only `run_agent.py` drifts from the accepted execution pins. Append its
SHA-256 without replacing older audited hashes or changing selection code.

## Required invariant

Unknown core bytes and foreign in-memory wrappers must still refuse selection
installation. Selected wire credentials remain request-local; middleware,
retry attribution and multi-home ownership must not bypass that identity.

## Source audit

The complete `run_agent.py` change since its previously accepted bytes is
core commit `5a2973ab08fcc07aaa1a65b8ea0a2f431d9b8984`:

- Previous digest: `a726413c551d8a49df8bcdec80c87b0aeebcc28f569901edc968809118adcd1e`.
- Added digest: `5ec88ecd0c0ad9b08a1060f9f870077c5a66f05a91f0c9ddde0eb8a8bc4ff68b`.
- `_ensure_db_session` selects asynchronous harness telemetry on TUI,
  desktop and GUI platforms, retaining synchronous telemetry elsewhere.
  Both the existing-row and newly-created-row paths use that selection.
- Read `agent/harness_telemetry.py`: the async helper starts a context-
  propagating daemon thread under a nonblocking per-agent lock. Its worker
  estimates prompt/tool-schema tokens and patches session model metadata.
  It neither selects accounts nor constructs clients or dispatches inference.
- Request factories, execution middleware, selected wire identity validation,
  retry recovery and the plugin's seam installation code are unchanged.
  All other execution and composition pins match the exact target core.

## Suggested verification mechanism

Run `scripts/test-all --hermes-core <target-core> -k account-usage` using
Python 3.14. The existing suite exercises unknown-hash and foreign-wrapper
rejection, selected-request wire identity, unavailable-selection refusal,
selected recovery, multiple homes and late-worker snapshots. Use synthetic
credentials and mock provider transports, never live inference.

Run `python3 plugins/account-usage/check_compat.py --core <target-core> --json`:
all execution and composition pins must match, with no skipped checks.
These checks establish compatibility, not activation in existing gateways.
