# pool-llm

Run script, eval, judge and batch LLM calls on the Hermes subscription account pool (the Claude Max `anthropic` and
ChatGPT `openai-codex` OAuth accounts in `hermes auth list`) instead of paid API keys, and stop agents from asking
the user to buy API credit before they tried it.

Native vetter sandboxes can use a separate bounded inherited-socket capability,
never the loopback server or copied OAuth files. Its explicit client API,
subscription-only boundary, supervisor lifetime and test limits are documented in
[native-vetter-channel.md](native-vetter-channel.md). This is not a general
HTTP proxy or an automatic gateway/provider override.

## Helper: `bin/hermes-pool-llm`

Re-execs `pool_llm.py` through the installed managed Hermes publication contract,
without executing a PATH-selected discovery command. `binding` reports read-only
selection provenance (no bootstrap, provider call or token read). See
[runtime-binding.md](runtime-binding.md) for the trust boundary and exclusions.

```bash
B=~/.hermes/plugins/pool-llm/bin/hermes-pool-llm
$B models                                                    # subscription models the pool serves (managed routing)
$B check                                                     # one ping per pool, exit 0 when both answer
$B ask --provider anthropic --model claude-sonnet-5-5 "hi"   # text on stdout
$B ask --provider openai --tier fast --json - < prompt.txt   # {text, provider, model, route}
$B serve --port 8765                                         # local SDK-compatible endpoint
eval "$($B env --port 8765)"                                # export URLs + private API token (do not log)
```

`models` lists every eligible subscription route per provider and tier, in registry preference
order (duplicates removed), not just the first model. Any listed model can be requested explicitly.

Without an explicit model, `ask --tier deep` and `complete(..., tier="deep")` try the selected
provider's subscription models in that tier's order. Each model first rotates through its eligible
accounts; on `PoolExhausted`, the next model is tried (for example Fable → Opus). Fallback never
crosses providers or uses metered routes. When all models refuse, the error names every model tried.
`ask` prints one fallback notice on stderr, and `ask --json` / `complete()` include `fallback_from`
(the first refused model, or null when no fallback occurred) and the actual served `model`.
Explicit models (`--model`, `client(model=...)`, or a `serve` request's model) never fall back.
With the managed registry off, the existing `DEFAULT_MODELS` tier choices remain unchanged.
Regression coverage: `tests/test_tier_fallback.py` uses a fake registry, pool and clients, without network.

`ask --json` includes Anthropic's `stop_reason`. A `refusal` (even with text), or
`max_tokens` with empty/whitespace-only text, exits 2 and names the stop reason on stderr;
stdout still contains the result in the requested format. These semantic failures are not
retried on other accounts. Nonempty partial answers remain successful. `complete()` preserves
the stop reason as metadata; this exit-status policy applies to `ask`, not the raw API proxy.
Regression coverage: `tests/test_ask.py` exercises both CLI output modes with mocked provider
responses, including thinking-only failures, successful answers and Codex compatibility.

`serve` lets an unmodified harness use the pool: `eval "$(hermes-pool-llm env)"` exports
(the command also unsets inherited `ANTHROPIC_AUTH_TOKEN` to prevent conflicting SDK headers)
`ANTHROPIC_BASE_URL=http://127.0.0.1:8765`, `OPENAI_BASE_URL=http://127.0.0.1:8765/v1`,
and `ANTHROPIC_API_KEY`/`OPENAI_API_KEY` containing this home's private token. It serves Anthropic `POST /v1/messages` (Claude
Code system prefix and `mcp__` tool names added for the OAuth token, tool names restored in the reply) and OpenAI
`POST /v1/responses` on the Codex backend (unsupported keys like `max_output_tokens`
and `temperature` dropped, `store=false`). `POST /v1/chat/completions` routes `claude*` models to Anthropic
and other models to Codex. Claude chat requests support function `tools`, `tool_choice` (`auto`, `none`,
`required`, or a named function), assistant `tool_calls` history, and `role: "tool"` results.
Replies preserve tool IDs/names, JSON-string `arguments`, text (or null), real token usage including cached
input, and `tool_calls`/`length`/`stop` finish reasons. Consecutive tool results are grouped into one user
message; `parallel_tool_calls: false` disables parallel tool use. Tool-chat content supports text only;
unsupported content or tool types fail explicitly. Codex chat tool requests return HTTP 400
`tools are not supported on this route` (use native `/v1/responses` for Codex tools).
Plain chat requests without tool fields/history keep their legacy response shape and behavior.

Chat `response_format` supports `json_object` and `json_schema` on every route,
including explicit models, class/auto failover and Claude function-tool chats.
A deterministic system instruction requests JSON only (no markdown); `json_schema`
includes the complete, canonically serialized `json_schema.schema`. Existing
system/developer instructions and the caller's request are preserved. This is a
prompt-based fallback for Anthropic and Codex subscriptions, not constrained
decoding: callers must still validate the output, even with `strict: true`.
Gemini additionally retains its native `response_format` passthrough. Absent/null
formats and `type: "text"` add no constraint; malformed/unsupported formats return
HTTP 400 before provider access. Regression coverage:
`tests/test_response_format.py` captures final SDK kwargs on all three providers.

This support is on the HTTP serve endpoint, not the text-only `complete()`/`client()` library helpers.
Regression coverage: `tests/test_chat_tools.py`. `POST /v1/embeddings` is forwarded to OpenRouter (key `OPENROUTER_API_KEY` from Hermes's `.env`; a bare model such
as `text-embedding-3-large` becomes `openai/text-embedding-3-large` and the reply names the model as asked; upstream
errors keep their status; the key is never logged). Each reply carries an `x-hermes-pool-route` header
(provider, model, account). Only models the managed routing registry lists as subscription routes are accepted.

### Responses terminal status

Buffered `/v1/responses` SSE emits `response.completed`, `response.incomplete`, or
`response.failed` according to the actual terminal status. Missing, unknown and
nonterminal statuses fail closed as `failed` in both HTTP JSON and SSE. Incomplete
metadata is retained; translated chat `length` supplies reason `max_output_tokens`.
Only chat `stop`/`tool_calls` and Anthropic `end_turn`/`stop_sequence`/`tool_use`
represent completion; unsupported stop reasons are not silently promoted.
This does not increase output limits, retry incomplete generations, synthesize a
final answer, or establish that a completed tool step is a final verdict.
Consumers must still require a final assistant message and their result schema.

`tests/test_responses_sse.py` covers translation and real loopback HTTP JSON/SSE
with synthetic upstream replies (completed/incomplete/failed/unknown/missing),
partial valid-looking JSON, empty output, metadata and tool event controls.
For an opt-in offline integration probe, run `bin/check-responses-terminal.py`
with the installed vet Python and explicit `--source`, `--baseline-source`,
`--adapter` and `--receipt` paths. It uses actual Codex plus the installed strict
adapter/schema parser, but every Responses byte is synthetic and no inference or
vet budget entry point is called. It checks rejection of incomplete/failed/unknown
responses, completed empty output and later errors, plus completed final and
shell-tool continuation controls. It is not a full-target vet or live-route proof.

The probe deliberately retains its `terminal-replay-*` directory beside the
receipt, including each isolated `synthetic-codex-*` home, raw stdout/stderr and
per-case `replay.json`. Paths are printed to stderr before execution, including
on failure. `retention.json` records lifecycle (`running`, `retained`, `failed`),
not a verdict. Only a newly created final receipt with `all_passed: true`, after
all assertions, is a passing run; existing receipt paths are refused. Timeouts
and malformed output remain errors and retain available partial output.

Reclamation is manual: archive needed diagnostics, verify the harness and all
descendants/writers have exited and no process holds files/cwd in the retained
tree, then remove that exact tree. Do not delete by age or just after the Codex
parent exits, and do not treat a free startup lock as proof of quiescence.
Codex 0.173.0's `core-plugins/src/manager.rs` starts curated sync in a background
thread; `startup_sync.rs` holds `.tmp/plugins.sync.lock` in that parent while
spawning Git under `.tmp/plugins-clone-*/.git`. Disposable Linux syscall traces
show Git fetch/index-pack writing there after the Codex process exits. The
parent's lock does not fence surviving Git writers. This explains a reproducible
cleanup race mechanism, not attribution of any historical failed run. Retention
avoids racing writers without retries, lock-file removal, exclusions, or weaker
completion/schema validation. Reserve disk space for retained homes. This is an
offline inference test, not a network sandbox: Codex may fetch public plugins;
never supply real credentials. `tests/test_terminal_replay.py` exercises cleanup
faults, late writes, malformed output, timeout evidence and nonzero exits.

### Local request boundary

`serve` accepts only non-browser clients. Every request must carry exactly one `Host`
header matching the bound loopback IP and actual port (for example `127.0.0.1:8765`),
and must not carry an `Origin` header, even an empty value or `null`. DNS aliases
(including `localhost` when the bound address is `127.0.0.1`), wrong/missing ports,
missing/duplicate Host headers, and non-loopback/wildcard bindings are refused with
HTTP 403 before reading JSON or accessing credentials/upstreams. Use the numeric
loopback URL shown above; ordinary Anthropic/OpenAI SDKs supply Host automatically
and do not supply Origin. `ask` and `check` use the library directly and are unchanged.

After those checks, every request (including health and OPTIONS) must authenticate
with `x-api-key: <token>` or `Authorization: Bearer <token>`. Missing, incorrect or
conflicting credentials return a fixed HTTP 401 before reading the body or touching
credentials/upstreams. Both headers may be supplied only with the same correct token.
`serve` and `env` create `<HERMES_HOME>/pool-llm/serve.token` if missing (0700 directory,
0600 exclusive/no-follow file, random `secrets.token_urlsafe(32)` contents). Existing
tokens must be regular non-symlink files, owned by the current uid, with no group/other
permissions; unsafe or invalid files refuse startup. Tokens persist without expiry.
Only `env` deliberately prints the token, as shell exports; never log its output or
enable shell tracing around it. Use the same HERMES_HOME for clients and server.
This blocks browser/rebinding and other local users without the token, not code
already running as your uid that can read your private files. Keep this endpoint on
loopback and do not publish it through a reverse proxy. `ask`, `check` and `models`
do not use HTTP and do not need the token.
Regression coverage: `tests/test_http_boundary.py` uses real loopback HTTP with
fake upstreams; existing ask/check and streaming tests cover client compatibility.

### Streaming Messages

`POST /v1/messages` accepts `stream: true`, including the Anthropic SDK's `messages.stream()`:

```python
import anthropic
client = anthropic.Anthropic()  # after eval "$(hermes-pool-llm env)"; SDK reads URL + token exports
with client.messages.stream(model="claude-haiku-5-5", max_tokens=256,
        messages=[{"role": "user", "content": "Explain server-sent events briefly."}]) as stream:
    for text in stream.text_stream:
        print(text, end="", flush=True)
```

Events are forwarded as SSE and flushed individually, with tool names restored in
`content_block_start` events. The response uses connection-close framing (no content length).
Quota rotation and auth recovery apply only until the first upstream event is received;
errors after that become an SSE `error` event and close the connection, never a replay on
another account. Before the first event, failures keep the usual JSON HTTP error responses.
OpenAI `/v1/responses` and `/v1/chat/completions`, and embeddings, remain non-streaming;
`stream: true` returns HTTP 400 naming `/v1/messages` as the supported streaming route.
Regression coverage: `tests/test_messages_stream.py` exercises incremental forwarding,
restored tools, pre-event quota/auth recovery, post-event errors, and non-stream compatibility.

On a 429/quota/credit error the account is marked exhausted in the pool and the call retries on the next account;
when all refuse it raises `PoolExhausted` (HTTP 429 from `serve`) naming the accounts tried.
For both Claude and Codex, a 401, `token has been revoked`, or `invalid_grant` first invokes the pool's
locked credential-store resync/OAuth refresh for the issuing account and retries once with a new client.
Persistent auth failure (or failed refresh) marks that account unhealthy with the pool's 401 cooldown and
rotates to the next account. The running daemon keeps the recovered credentials; no restart is needed.
Other errors (for example malformed requests) still propagate without rotation.

Not covered: embeddings (no pool path) and models the pool doesn't carry; those still need a paid key.

### Metrics (`GET /metrics`)

`serve` exposes Prometheus text format at `GET /metrics`. It is the only route that skips the token
(scrapers cannot hold it); the loopback-bind, exact `Host` and no-`Origin` checks still apply, so
non-loopback binds, rebinding hosts and browsers get 403. `/metrics/`, `/health`, `/status` and every
other path still need the token. The payload contains bounded aggregate labels including resolved model IDs:
no account/session/card IDs, prompts or errors. Counters are process-local and reset on restart; do not publish this
port through a proxy.

| series | labels | meaning |
|---|---|---|
| `hermes_llm_pool_requests_total` | `provider`, `status` | one per real upstream attempt, success or failure |
| `hermes_llm_pool_request_duration_seconds` (histogram) | `provider` | latency of those same attempts (streaming: time to first event) |
| `hermes_llm_pool_http_responses_total` | `provider`, `status` | one per HTTP response the server sends (incl. local 400/401/403/404/429), by the last provider the request reached, else `none` |

Semantics: an upstream 429 counts even when rotation or failover then succeeds, so one client request can
add several upstream attempts but exactly one HTTP response; the two counters are different units and must
not be summed. An auth refresh retry and a 5xx retry are separate attempts. Refusals that never reach an
upstream (bad token, rejected host, spend caps, no account left) are HTTP responses only. A Codex
`content_filter` on an upstream 200 counts as `200`. Embeddings count under `provider="openrouter"`.
Not counted: `/metrics` scrapes, and errors after a stream has started (the attempt counts as `200`).
Labels come from closed sets (`anthropic`, `openai-codex`, `xai-oauth`, `gemini`, `openrouter`, `none`,
else `other`; status is a common exact code, else its class like `4xx`, else `error`), so series count is
bounded; updates take one lock and are safe under the threaded server.
Regression coverage: `tests/test_metrics.py` (real loopback HTTP with 429 rotation, exhaustion, streaming,
local refusals, auth boundary, label bounds, concurrency).

### Token counters and minute export

`hermes_llm_pool_tokens_total{provider,model,kind,source_class}` records raw provider usage before
protocol translation or policy reroute. `kind="io"` is provider input + output; `kind="cache"` is
Anthropic cache read + cache creation or OpenAI-compatible cached input. Anthropic cache tokens
are separate from its input count; OpenAI cached input is already included in input, so do not sum
io + cache as a provider-independent total. Native Gemini usage includes reported thoughts in output.
Missing usage is never estimated; missing resolved model is `unknown`, not the requested alias.
Actual model IDs are preserved only when present in `telemetry.MODEL_LABELS`; unlisted IDs become
`other`. Operators can add up to 128 explicit model IDs via comma-separated `HERMES_POOL_TOKEN_MODELS`
at process startup. This preserves a strict bound even for adversarial upstream strings.

Attribution headers are optional and advisory, never authorization:

- `X-Hermes-Source-Class`: interactive, product, background, cron, triage, summary, self_work, worker.
- `X-Hermes-Host`: hub, worker, desktop (a host class, not a hostname).
- `X-Hermes-Lane`: hermes, product, research, ops.

Missing/empty values become `unknown`; other values become `other`. Host/lane are retained only in
minute export, not Prometheus labels. Context is scoped to one HTTP request across all retries/failovers.
Each completed upstream response counts once, including a content-filter response before reroute;
local synthetic SSE replay adds nothing. Live Anthropic SSE merges start + cumulative final usage,
and interruption records only usage received before disconnect (unreported tokens cannot be recovered).

Authenticated `GET /v1/usage/minutes` is the lightweight Slice 2 export hook (no timer, disk or external
IO on the hot path). It returns version 1, `process_started_at` (nanoseconds, a restart discriminator),
and rows with `minute` (UTC epoch seconds at completion), provider/model/kind/source_class/host/lane
and tokens. It retains current + previous minute, expires old buckets even without traffic, and reads
non-destructively. Poll at least once per minute and upsert/deduplicate by process_started_at + minute
+ all labels; never add the same bucket on every poll. Current minute is provisional. Restarts lose
unexported minute data; this is not a durable billing ledger. Consumers must handle process resets.

Required invariant: scraper ingestion retains `hermes_llm_pool_tokens_total` and uses process-reset-aware
counter queries. Suggested mechanism: add `tokens_total` to an existing metric-name keep allowlist;
verify both `/metrics` and the scraper query API after service reload. No scraper is bundled here.
Tests: `tests/test_token_metrics.py` covers raw provider formats, Responses final SSE usage, real HTTP
Anthropic SSE, retry/policy-failover accounting, attribution/auth, bounded labels, retention and concurrency.

## Hooks

- `transform_terminal_output` / `transform_tool_result` (terminal, execute_code, process): output containing
  "credit balance is too low", "no credits remaining" or `insufficient_quota` gets one line naming the helper.
- `pre_tool_call`: a `kanban_block`, `kanban_ask_human`, blocked `kanban_create`, `inbox_post` or `action_request` asking the user to add
  or buy API credit (or linking the Anthropic/OpenAI billing pages) is refused once per session when the session
  never ran the helper. Retrying goes through. Only LLM provider credit counts (the same `_about_llm_credit` check as
  the coach rule: the billing target nearest the ask, by sentence then paragraph, decides): an ask to raise the
  GitHub Actions spending limit or fund AWS/Vast/Cloudflare passes, while a bare "add $250 of credit" still holds.

The coach plugin's `credit_ask` reply rule is the final-reply half of the same guard.

## v2 Multi-Model Auto-Failover Router

`router_v2.py` + `pool_llm.py` turn `hermes-pool-llm` into a dynamic auto-failover router across Hermes subscription pools (`anthropic`, `openai-codex`, `xai-oauth`) and metered `gemini` fallback (`gemini-3.8-flash`, `gemini-3.1-pro-preview`, `gemini-4-carbon`):

- **Live headroom scoring:** Scores subscription pools from `~/.hermes/llm_pacing.json` `v2.pools` per-account `(1 - used_7d) * (1 - used_5h)` combined with live `pool.entries()` availability and circuit breakers. Ignores legacy static route `weight` values.
- **Transparent failover (429 / quota / 5xx):** Automatically fails over across providers within the active tier on `429`/quota exhaustion or transient `5xx`/timeout errors without poisoning OAuth credentials on `5xx`.
- **Safety-refusal reroute:** Detects `content_policy_blocked` / `content_filter` cybersecurity false positives from OpenAI Codex and transparently retries on Anthropic or Gemini across `complete()`, `/v1/chat/completions`, `/v1/responses`, and `/v1/messages` (including SSE), setting `x-hermes-pool-route` (`rerouted_from`, `reroute_reason`). Pass `X-Hermes-No-Reroute: 1` or `reroute_on_policy_block=False` to opt out.
- **Interactive reserve & shedding:** Reserves 20% headroom (`HERMES_POOL_INTERACTIVE_FLOOR=0.20`) exclusively for interactive chats and human-created cards, and sheds `cron`/`triage`/`summary`/`self_work`/`background` workloads below 30% (`HERMES_POOL_BG_SHED_THRESHOLD=0.30`) with HTTP `429` (`Retry-After: 300`) and no metered Gemini spill.
- **4-tier routing & self-work cap:** Forces `cron`/`triage`/`summary`/`heartbeat` onto `fast`, restricts `deep` to `interactive`/`architecture`/`security`/`escalation`, and enforces a `<=10%` daily token ceiling for `self_work` (`HERMES_POOL_SELF_WORK_MAX_SHARE=0.10`).
- **Pre-call Gemini spend caps:** Tracks spend atomically in `~/.hermes/pool-llm/gemini_spend.json` and enforces daily (`HERMES_POOL_GEMINI_DAILY_CAP_USD=3.00`) and monthly (`HERMES_POOL_GEMINI_MONTHLY_CAP_USD=90.00`) USD caps before calling Google.
- **Inspection & headers:** Run `hermes-pool-llm status [--json]` or authenticated `GET /v1/router/status` (`/status`). HTTP callers may tag workloads via `X-Hermes-Workload`, `X-Hermes-Task-Creator`, `X-Hermes-Deep-Reason`, `X-Hermes-Escalated`, and `X-Hermes-Auto-Failover`.

## Tests

```bash
cd ~/code/hermes-mods/plugins/pool-llm && uv run -q --with pytest python -m pytest -q -p no:cacheprovider tests
```

Focused v2 router suites:
- `tests/test_router_v2_headroom_and_caps.py`: dynamic headroom scoring, interactive 20% floor, <30% background shedding, 4-tier enforcement, 10% self-work daily token cap, pre-call Gemini daily/monthly USD caps.
- `tests/test_router_v2_failover_and_reroute.py`: 429/5xx cross-provider failover, circuit breakers, `content_policy_blocked` rerouting across Python & HTTP/SSE endpoints, and `/v1/router/status`.
