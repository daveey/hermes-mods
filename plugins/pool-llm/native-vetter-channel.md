# Native vetter subscription channel v1 (design before implementation)

Select candidate (b): a connected, unnamed AF_UNIX SOCK_STREAM socketpair. The
trusted per-invocation supervisor owns one end; the native payload inherits only
the other end as stdin (fd 0). stdout/stderr retain their existing result pipe.
No listener, pathname, port, reverse proxy, OAuth file, provider bearer or generic
HTTP CONNECT service is exported. This works with bubblewrap versions without
--preserve-fds: stdin survives its normal descriptor cleanup. The sandbox may
remain completely offline; neither seccomp nor cgroup egress is relaxed.

The channel is a capability, not an OAuth credential. Credential-owner pool-llm
runs outside the sandbox under its existing authorized profile. Its only upstream
is the shared Codex subscription pool, filtered to auth_type=oauth. The service
uses the existing pool-llm Codex Responses adapter and shared pool cooldown/rotation
logic; it never calls Gemini, paid providers, generic URL resolvers or the public
loopback HTTP server. No new key/credit or credential copy is involved.

Protocol: 4-byte unsigned big-endian length followed by strict UTF-8 JSON. Each
request has exactly version=1, invocation_class=native-vetter, invocation_id,
origin=pool-llm+fd://native-vetter/v1/responses, provider=openai-codex,
billing=subscription, sequence and body. The invocation id and allowed exact
model are supervisor-bound, not supplied as authorization by the payload. Core
class_routing.wire gains an explicit separate channel verifier for this invocation
class; existing generic OAuth/runtime/native HTTPS fences remain unchanged. The
channel verifier rejects every other URL, provider, billing group, method/path,
extra envelope field and model. It is not a generic agent-provider override.

Supervisor limits: caller chooses a 1..300 second monotonic lifetime, 1..16 total
requests, 1..4 MiB aggregate input and 1..8 MiB aggregate output; implementation
hard maxima are not extensible by payload. One serialized request at a time;
strict contiguous sequence; consume request count/input before upstream dispatch.
Body permits model, input, instructions, tools, tool_choice, reasoning and
parallel_tool_calls only; store/stream are supervisor-selected. No URL/header/
credential override, remote tool endpoint or arbitrary provider option. All JSON
rejects duplicate keys and nonfinite numbers. A framing error, timeout, budget
exhaustion or upstream failure permanently closes the channel; no ambiguous retry
or fallback. Only public model response JSON returns, never credential objects,
exception details, upstream headers or refresh data.

The owner retains its serving task/thread and joins it before claiming auxiliary
closure. EOF/revocation prevents any subsequent dispatch; an in-flight request is
bounded by the remaining lifetime and must be joined, never reclassified as native
payload closure. The supervisor must retain the exact native generation/attempt
binding when creating the channel and may not share it between attempts. No
production provisioning/manager restart is part of this implementation.

Implementation refinement after review: `SubscriptionChannel` runs only from a
dedicated single-threaded Linux supervisor with default SIGCHLD/reaping custody.
Its exact child has a retained pidfd and waitpid-based join; channel EOF is never
used as an exit witness. The child resets/unblocks its alarm and termination
signals, enforces the invocation's remaining wall lifetime and a fixed 1 GiB
RLIMIT_AS, and closes unrelated inherited descriptors. Revocation signals only
that retained child, joins it, and refuses unknown closure. A caller using the
lower-level `serve` API must supply equivalent process/deadline/resource custody.
The wire byte budgets count JSON payloads (each four-byte prefix is separate).
Responses are buffered before their wire-output budget check; the address-space
limit bounds owner allocation, not the provider's token generation.

Maintenance-HTTP correction (design before correction): the inference SDK fence
alone does not protect pool selection. Quota probes and OAuth refresh happen
before inference, including cooling-row and auth-recovery selection. Required
invariant: every credential-bearing maintenance request in this invocation uses
only GET https://chatgpt.com/backend-api/wham/usage or POST
https://auth.openai.com/oauth/token, without environment proxies or redirects.
No generic core route or default is widened or changed.

Suggested mechanism: in the dedicated single-threaded credential-owner only,
replace the Codex maintenance-client factory for the dynamic extent of the whole
load/select/rotate/inference operation, restoring it in finally. Retain the
core response-body cap, bound timeout by remaining lifetime, disable trust_env
and redirects, and install an exact method/URL request hook before any transport
send. Reject routing-client options rather than allowing another transport.
The same scope covers refresh retries and newly synchronized pool rows. Refuse
threaded or nested use before installing the process-local adapter. This is not
a gateway-wide HTTP monkeypatch and not a configurable upstream allowlist.

Explicit client: `agent.class_routing.channel.ChannelBinding` and
`VetterChannelClient(binding, fd=0).responses(body)`. Explicit helper:
`native_vetter_channel.SubscriptionChannel(binding)` exposes `payload` only for
the supervisor's native launch; close that supervisor copy with
`release_payload()` after duplication, and call `revoke_and_join()` before any
auxiliary closure claim. No environment or base_url override is installed.

Native integration: a trusted constructor-only channel factory receives the exact
NativeRef and owner, returns a connected socket for stdin, and is never selected
by RPC argv/env. The root native broker closes its copy immediately after launch.
The supervisor owns the other endpoint and final join. Reserved channel env is not
authority; the client receives invocation/model explicitly. No coordinator code
is changed by this card. Integration must count the credential-owner serving task
as auxiliary work and retain existing source/native/CP controls.

Acceptance: unit framing/budget/replay/paid/URL/model/credential-leak tests; actual
core verifier tests; actual Codex subscription inference through the unchanged
native offline sandbox using inherited stdin, alongside failed loopback/other
origin/paid attempts. Offline stubs are not online qualification. Review and CI
must cover exact final revisions before landing. Production installed eligibility
and parent CurrentCoordinator qualification remain separate.
