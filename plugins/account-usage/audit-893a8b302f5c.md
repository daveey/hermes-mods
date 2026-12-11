# Account selection audit: core 893a8b302f5c

Core: `893a8b302f5caa072162fcc21dd030b7fba9a8fb` (pool-llm routing and attribution).

## Required invariant

A selected Anthropic or OpenAI Codex account remains request-local: the final wire
credential must match the selected snapshot, unavailable selection must never send
another account, and unknown core bytes or foreign wrappers must fail closed.
Previously audited core versions must remain accepted during mixed-core rollouts.

## Audited changes

Compared the three changed pinned files with their previously accepted versions
at core `6fc3abe42ae`:

- `agent/client_lifecycle.py`: pool providers add route headers, a session component
  to their Anthropic cache keys, and session kwargs to native builders. The plugin's
  selected-account key remains a supported six-element tuple. The builder accepts
  an optional seventh element and otherwise uses the agent session; the new helper
  returns no extra kwargs for `anthropic` or `openai-codex`.
- `agent/agent_runtime_helpers.py`: client-header merging delegates to
  `merge_pool_llm_default_headers`, preserving existing keys case-insensitively.
  Pool-only URL normalization and attribution kwargs are added to switch/rebuild
  paths. Native provider destinations retain their existing URL/credential behavior.
- `agent/anthropic_adapter.py`: optional caller headers and pool session attribution
  are forwarded through native builders. Single-credential SDK omission headers are
  still installed; the plugin's selected-client final-header validation remains in
  force after construction. Selection does not supply the new caller-header kwargs.

The plugin only permits selection for `anthropic` and `openai-codex`, not the new
pool provider aliases. No selection wrapper or pin-check implementation changes
are needed. Only the following audited SHA-256 values are appended:

| File | SHA-256 |
| --- | --- |
| `agent/client_lifecycle.py` | `df1d2e6d0b9887865711842072446c15378914935e459958ae62b4f8a065b716` |
| `agent/agent_runtime_helpers.py` | `2047baa52ddfa03d75a76d5d606b3d008514872852b90ae1f4f1443e4e8fe215` |
| `agent/anthropic_adapter.py` | `634849acf365303778f6ddb9d80c8c99f59afc1875413b14bfff3f19743c4f66` |

## Suggested verification mechanism

Run from an isolated hermes-mods worktree:

```sh
python plugins/account-usage/check_compat.py --core /path/to/core
scripts/test-all --hermes-core /path/to/core -k account-usage
```

`tests/test_pin_lists.py::ShippedPins::test_pool_llm_attribution_audit_is_shipped`
asserts both old and new digests remain accepted. Existing pin-list negative tests
reject unknown/malformed/missing files. The whole account-usage suite exercises
real Anthropic wire clients, Codex SSE recovery, unavailable-selection no-send,
foreign-wrapper rejection, concurrent installs and multi-home isolation. This audit
does not claim a reload or live gateway deployment.
