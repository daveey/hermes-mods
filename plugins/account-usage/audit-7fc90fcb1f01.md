# Execution compatibility audit: core 7fc90fcb1f01

Target: public core `7fc90fcb1f015ab0d886e3e67657c40426a320c8`, the exact
checkout reported by failing plugin-suites run 48191407745 and public core main
at audit time. This repair changes only the additive execution pins and this
source/verification receipt, not core, selection implementation or assertions.

## Required invariant

Unknown core bytes and foreign in-memory wrappers must refuse installation
before any seam is patched. Selected credentials remain request-local; late
middleware cannot override the selected wire identity. Recovery retains the
existing selected-attempt attribution and request-local retry rules. Previously
audited versions remain accepted.

## Source audit

Compared the three drifted files in full against accepted core
`76f43d4626624cc5bdb27c32b12329397f801d2e`. All three changes originate in
`f8ed8af8e51` (transactional context pruning). Every other execution-pinned file
already matches an accepted digest.

| File | Accepted digest | Added target digest |
|---|---|---|
| `run_agent.py` | `2bb11c19a0690efae4694af6d2ec67911bdbe903f87542ab105f2f6c7b3a1f32` | `6e286fbcb259267d89b7ecd532d9cd3d7263e99b7978dfd1e4e3c95fe766e0da` |
| `agent/turn_api_error.py` | `4555f2abda52cf50f55af709a7203d9f6c6ff0866ee66771384060fab112120b` | `2a35ab67f350e6dddc4e4307c7853df6cf3749b326bce02d3b95041de8cf4631` |
| `agent/turn_response_check.py` | `b92dbac8a1ba7b4946f399d597a3f1094d7fb4da2fe133aadec7e6e5e183affd` | `415e20e856161d962791884ea8352442915363f9b45b5fb126a799a033c2c9f6` |

- `run_agent.py` initializes `ContextPruneRuntime` after agent initialization;
  the only other hunk shortens a tool-execution docstring. It does not change
  request-client factories, middleware dispatch or credential state.
- `handle_api_error` now attempts pending-prune rollback before ordinary
  credential recovery. Read the target `agent/context_pruning/runtime.py` and
  `agent/context_self_prune.py`: rollback requires a pending edit and a history
  rejection (400/422 or pairing-specific rejection), restores messages once,
  clears the pending state and rebuilds the next request. With no pending prune
  it does nothing. This is a new logical attempt through existing middleware,
  not a second send hidden inside the selected credential's request factory.
  Selection is intentionally for one execution attempt, not a pin on all later
  calls in a turn; the existing retry boundary clears stale failed-attempt state.
  Ordinary selected-429 pool recovery remains on its original path.
- `check_api_response` now accepts a pending prune before recording response
  finish metrics. If its persistence cannot be made durable it ends the turn
  non-retryably; it does not replay the provider call. Without a pending prune
  acceptance is a no-op. Neither hook constructs or swaps a credential/client.
- Installation still checks every pinned file, then verifies the live boundary
  and seam code objects before patching. No unwrapping exception, automatic
  hash refresh or new trust of unknown future core bytes was introduced.
  `selection.py` is unchanged, so peer composition pins need no refresh.

## Suggested verification mechanism and observed results

Used Python 3.14.9 with the exact target core and the production interpreter's
installed dependency environment. No live credentials or provider traffic.

- Baseline `scripts/test-all --hermes-core <core> -k plugins/account-usage`:
  account-usage FAIL, 312 passed, 93 failed, 24 skipped; repo-guards PASS,
  57 passed, one SQLite-build-dependent skip. Compatibility drift identifies
  precisely the three files above.
- After the additive refresh,
  `scripts/test-all --hermes-core <core> --exact -k plugins/account-usage`:
  PASS, 401 passed, zero failures/errors, 24 skipped. Existing unknown-pin,
  foreign-wrapper, customized-seam, multi-home, selected wire identity, real
  Anthropic worker-wire and Codex SSE selected-429/recovery tests are unchanged.
  Skips are existing unavailable optional core features and disposable CP/PG
  fixtures, not a relaxation introduced by this repair.
- `check_compat.py --core <core> --json`: `ok: true`, no drift or skipped pins.
- Independent source audit approved the three additive hashes after reading
  the core changes and pruning/selection implementations; independently ran
  the compatibility checker. It did not claim a second suite execution.

These are source compatibility and synthetic execution results, not evidence of
activation in existing gateway processes or a fleet rollout. Publication and
GitHub CI receipts are tracked separately by the repair card.
