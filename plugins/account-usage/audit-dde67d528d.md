# Compatibility audit: model/provider coherence

Audited core: `832a9be33c9c717569652c173d6e133766a31c90`.
Comparison: previously admitted `b52f404c83b90d3e912978e5229dac92b5eb0606`.
The complete 13-file pin inventory was compared byte-for-byte. Eleven files
are identical and admitted; only the following two files differ, from core
commit `dde67d528d`.

## Complete changed seams

`agent/agent_runtime_helpers.py`:
- `_persist_switch_billing_route` now strips the model/provider strings and
  refuses persistence when `static_model_provider_conflict` finds a conflict.
  The persisted provider is the normalized string; base URL and billing mode
  still come from the current agent. This is billing-route metadata, not
  credential selection. Missing session DB/session ID still returns early;
  store/legacy update failures still log rather than changing credentials.
- `switch_model` has formatting changes and combines two plain attribute
  reads into a tuple assignment. Destination resolution, snapshot/rollback,
  credential-pool reload, client rebuild, capability publication, pending
  selection invalidation and the final persistence call are unchanged.
- Old digest: `5067f7e8829f67983a03d5c401b6c082e753b540172d1aedae5025545dfa992c`.
- New digest: `997e8c716603428b0d843b677f438388ff979b0c6d8fe21ffa94eb1abdf33ba8`.

`agent/turn_recovery.py`:
- `nonretryable_client_error_result` omits `_dump_api_request_debug` when the
  classified reason is `model_not_found`. Other terminal 4xx reasons retain
  the existing dump behavior. Status flushing, sanitized error summaries,
  guidance, persistence and result construction are unchanged. This reduces
  request-data exposure for this error; it does not retry or dispatch through
  another account or weaken failure attribution.
- Old digest: `55a2dee040fdb6ce6e3b518155c9bb450924ccefdf45c9d578757324900cf45d`.
- New digest: `2d3d092558e3b56a5b21347b80a827ea31f9117240557d8dc23a4d457fc18dba`.

## Identity, privacy and execution boundary

The plugin's request-local ContextVar snapshot remains the authority for
selected Anthropic/Codex credentials, not shared pool.current(). Provider,
model and endpoint checks precede dispatch, explicit identity headers are
refused, and constructed clients are checked before sockets open. Managed
routing still refuses manual selection. Recovery retains the selected
attempt's token and entry ID, with no shared-client swap. All those plugin
implementations and the corresponding 11 other pinned core files are
unchanged by this compatibility repair. Additive pins preserve mixed-core
rollouts; unknown/missing/malformed pins and foreign/live-code mutations
continue to fail closed. No production Python guard is modified.

## Regression evidence

Before admitting these hashes, the complete supported-core account-usage
suite reproduced 93 failures, 291 passes and 12 skips on the pinned core.
The added shipped-pin test separately fails on both missing hashes while
requiring both previously admitted hashes to remain. Use the complete
supported-core suite (including real local mock-wire, recovery, privacy,
foreign wrapper, multi-home and ownership controls) and the normal canonical
publication/hosted CI gates to verify the resulting head. Core's existing
`test_model_provider_coherence.py` covers conflict persistence refusal and
model-not-found dump omission. Source admission is not deployment or
cutover evidence.
