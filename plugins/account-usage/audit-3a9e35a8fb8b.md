# Execution compatibility audit: core 3a9e35a8fb8b

Target: public core `3a9e35a8fb8b27a0758faa2c811ddd4dfd832f96`, reported by
plugin-suites run 48205867439 and core main at audit time. Only one execution
pin drifts: `run_agent.py`. This repair appends its audited digest without
changing core, selection code, existing accepted hashes, or test assertions.

## Required invariant

Unknown core bytes and foreign in-memory wrappers still refuse installation
before patching. Selected credentials remain request-local and cannot be
replaced by late middleware. Existing selected-attempt attribution, retry
recovery, multi-home isolation and late-worker ownership remain unchanged.

## Source audit

Read the full `run_agent.py` diff from previously accepted `f8ed8af8e51` to
the target. Its changes originate in `5548aed373b` (frontier-minimal tool
surface and session telemetry).

- Previous digest: `6e286fbcb259267d89b7ecd532d9cd3d7263e99b7978dfd1e4e3c95fe766e0da`.
- Added digest: `a726413c551d8a49df8bcdec80c87b0aeebcc28f569901edc968809118adcd1e`.
- `_ensure_db_session` records harness metadata for both existing and newly
  created session rows. Read `agent/harness_telemetry.py`: it estimates prompt
  and tool-schema token counts locally and patches session model metadata.
  It does not choose credentials, create provider clients, or send requests.
- `_reset_session_state` refreshes harness toolsets at the new session boundary.
  Read `refresh_harness_toolsets_at_boundary` and the refresh implementation in
  `agent/tool_snapshot.py`: it rebuilds tools when the harness profile changes,
  not credential pools or selected provider identity.
- The middleware, client factories, wire identity validation and recovery
  seams are unchanged. Installation continues checking every file pin and live
  seam code object; no automatic trust of future bytes or wrapper unwrapping
  exception was introduced. `selection.py` is unchanged, so composition pins
  need no refresh.

## Suggested verification mechanism and observed results

Used Python 3.14.9 and the exact target core, with synthetic credentials and
mock provider transports, not live provider traffic.

- Baseline `scripts/test-all --hermes-core <core> -k account-usage`:
  account-usage FAIL (312 passed, 93 failed, 24 skipped); repo-guards PASS
  (57 passed, one SQLite-build-dependent skip).
- After the additive pin, the identical command passes both suites:
  account-usage 401 passed, zero failures/errors, 24 skipped; repo-guards
  57 passed, zero failures/errors, one skip. Existing tests exercise unknown
  hashes, foreign wrappers, selected wire identity, multi-home installation,
  real Anthropic worker-wire and Codex SSE selected-429/recovery behavior.
  Skips remain optional core features and unavailable disposable CP/PG fixtures.
- `check_compat.py --core <core> --json`: exit 0, `ok: true`, no drift and
  no unchecked pins.
- An independent source reviewer approved the additive hash after inspecting
  the complete core diff, helper implementations and selection installation/
  dispatch guards, and independently ran the compatibility checker.

These results establish source compatibility and synthetic execution, not
activation in already-running gateway processes or a fleet deployment. GitHub
publication and exact-head CI evidence are recorded on the repair card.
