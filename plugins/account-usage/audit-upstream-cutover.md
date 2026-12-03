# Audit: `daveey-hermes` upstream-cutover core (`1ae02a3ed3f`)

Target core: `/Users/daveey/code/_wt/core-upstream-cutover` (`realign/upstream-work`, HEAD `1ae02a3ed3f5a504055d4740d27ba6b54d14ef33`).
Fork `main` pins remain intact alongside the appended upstream-cutover digests for dual compatibility.

## Refreshed pins

### `plugins/account-usage/execution-compatibility.json` (appended)
- `agent/client_lifecycle.py`: `12457ab2719a93ee46f4371d5595ca5d12edea0fa7d504034d383f5cdfcb343b`
- `agent/chat_completion_helpers.py`: `6610625d9d01243aa3216a499e7559cdc723afc5cbb8dc222b3689568af42b57`
- `agent/turn_api_call.py`: `a4302155cff5ee76cfc86d5d5b158778d170db1f3d1b780c3e9eeb6be6ae37de`
- `agent/agent_runtime_helpers.py`: `5067f7e8829f67983a03d5c401b6c082e753b540172d1aedae5025545dfa992c`
- `run_agent.py`: `87c33a54904bc99460d9c2be6e85a30b4b44f353b728333eda0be5ae49d34b38`
- `agent/codex_runtime.py`: `aa37e3a190c532f67902f7a1fdee4c301b7e00eb798f00d0ed13f189b4917ef1`
- `agent/anthropic_adapter.py`: `982a46194dd56cbd0637bf89ffdcce8c76cff1403b3ad2a201f0d24b4d1096ae`
- `agent/credential_pool.py`: `0a67c9306390f7b8dbf9858007cacbc67202b7ca2feba1f686115b2d8f33b0b9`
- `agent/turn_recovery.py`: `55a2dee040fdb6ce6e3b518155c9bb450924ccefdf45c9d578757324900cf45d`
- `agent/turn_api_error.py`: `4555f2abda52cf50f55af709a7203d9f6c6ff0866ee66771384060fab112120b`

Unchanged across cores (already matched): `agent/chat_completion_nonstream.py`, `hermes_cli/middleware.py`, `agent/turn_response_check.py`.

### `plugins/fast-rate-limit-fallback/compatibility.json` (appended, Python 3.14 AST)
- `agent.turn_recovery:route_classified_error`: `4499c0b23e971585b9e449f009a600e8f9758c7fefb8ab16056be9d09cbb52e9`
- `agent.turn_api_error:handle_api_error`: `78e1b9eaaa392884493b715ece70617535468496cfdde2e089193d6586dac9fe`

### `plugins/fast-rate-limit-fallback/account-usage-compatibility.json`
- Updated `selection_sha256` to `97b959bd56be58df8f66db8c5c6636614a0ca56ad3c3f13f0f23b4a730c26fbc` after the `selection.py` changes below.

## Seam & compatibility audit

1. **`agent/client_lifecycle.py` & `agent/class_routing/*`**:
   - Replaced `agent.model_routing_managed` / `agent.model_routing_runtime` with `agent.class_routing.gateway.verify_agent_request`, `agent.class_routing.gateway.refresh_anthropic`, and `agent.class_routing.wire.fence_sdk_client` (using `agent._subscription_class_route` + `model_routing.enforce_subscription_only` in `class_routing.gateway.managed`).
   - Updated `selection.py:managed_routing_refusal` to check `agent._subscription_class_route` alongside `agent.model_routing`, and fall back to `agent.class_routing.gateway.managed(load_user_config_effective())` when `agent.model_routing_managed` is absent (failing closed on unreadable config).
   - `_request_anthropic_client_key` added a 6th element (`provider`), and `_build_anthropic_client_for_key` tolerates 5- or 6-tuples (`key[5] if len(key) > 5 else getattr(self, "provider", None)`). Updated `selection.py:anthropic_factory` to pass the 6-tuple with `snapshot.provider`; fork `main` ignores `key[5]`.
   - `_adopt_anthropic_token` extracted `_move_anthropic_token_holders`; `tests/test_selection.py` binds it when present.
   - `agent/credential_pool_disabled` is absent on upstream-cutover (optional in `selection.py` / `telemetry.py`; guarded in `tests/test_telemetry.py`).
   - `agent/codex_entitlements` is absent on upstream-cutover (optional in `selection.py`; `test_codex_choice_applies_core_plan_gate` skips when absent).

2. **`agent/agent_runtime_helpers.py`**:
   - `_recover_rate_limit` now requires keyword-only `model` (passed by `recover_with_credential_pool`). Updated `plugins/fast-rate-limit-fallback/__init__.py` (`rate`) to accept and forward `**extra` so both `main` and upstream-cutover signatures work.
   - `first_429_rotates` checks `_idle_sibling(pool, failed, model)`; `recover_with_credential_pool` and `switch_model` seams remain dynamically forwarded from `run_agent.py` / `client_lifecycle.py`.

3. **`agent/turn_recovery.py`, `agent/turn_api_error.py`, `agent/turn_api_call.py`, `agent/chat_completion_helpers.py`, `run_agent.py`, `agent/codex_runtime.py`, `agent/anthropic_adapter.py`, `agent/credential_pool.py`**:
   - `route_classified_error` and `handle_api_error` preserve `recovered_with_pool`, `error_context`, and `_pool_may_recover_from_rate_limit` semantics for `fast-rate-limit-fallback`, and `recover_with_pool_unless_declined` continues calling `agent._recover_with_credential_pool`.
   - `perform_api_call` still owns `run_llm_execution_middleware` (`calling_agent()` frame match) and calls `verify_agent_request` before `interruptible_api_call` / `interruptible_streaming_api_call`.
   - `anthropic_adapter.py` (`build_anthropic_client` accepts `provider=`) and `codex_runtime.py` (`run_codex_stream` applies `fence_sdk_client`, no-op unless `_subscription_class_route` is set) preserve request-local client invariants.
   - `credential_pool.py` preserves `PooledCredential`, `_exhausted_until`, `_decode_jwt_claims`, `mark_exhausted_and_rotate`, and `entries()`.
