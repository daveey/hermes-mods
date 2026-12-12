# Runners inventory and diagnosis

Validation, persistence, pure health rules, bounded GitHub/SSH collection and a
cached authenticated dashboard API. Import and `register(ctx)` remain inert:
collection starts only through the explicit supervised entry script. Mutation,
dispatch and workspace execution remain disabled. The Desktop repair-chat path is
retired, including on older cores. The stored `repair_sessions` flag still gates
legacy reservation visibility, independent verification and maintenance; it no
longer advertises or enables chat creation.

Optional [App inventory routing and shared PAT budget](APP-INVENTORY.md) includes
runtime fields, incomplete-cache semantics, and the required ledger-safe rollback
order. Reverting code before migrating the capped ledger is not safe.

## Test dependency compatibility

Both the standalone runners workflow and `scripts/test-all` compose
`scripts/test-constraints.txt`. FastAPI 0.165.1 requires OpenTelemetry API >=1.44,
but its native telemetry still passes optional logger arguments positionally;
API 1.46 changes those arguments to keyword-only. The supported test range is
`opentelemetry-api>=1.44.0,<1.46.0` (currently resolves 1.45.3).
This is a test-environment contract, not a production dependency migration.
Telemetry stays enabled with its native defaults. Real `/healthz` and
`/openapi.json` requests in `test_dependency_compatibility.py` exercise that ABI.
The shared test site refreshes after missing or changed constraint receipts and
records success only after installation completes. The isolated runners override
remains core-free Python 3.14; the standalone workflow tests Python 3.11 and 3.14.

## CI panel inventory and freshness

The panel discovers runners from complete GitHub scope enumerations, not host
bindings or a runner-name allowlist. Repository-level registrations require the
actual workload repository to be enrolled: an organization runner list does not
include them. Two repositories with similar names can both remain valid; canonical
rename maintenance cannot identify which one runs a workload. Verify the enrolled
repository against its Actions runner endpoint when a new runner is missing.

Fleet slot history uses each runner's `meta.provenance` observation timestamp from
the inventory service. The CI footer distinguishes GitHub observation age from
transport receipt age; polling or push heartbeats never renew the source age.
Unknown source timestamps remain explicitly unknown.

## Aurora storage boundary

Aurora selection requires a resolved bearer token. Local explicit test paths stay
SQLite unless forced; shared environment parsing comes from `plugins/aurora_cp.py`.

The supported CP `records/batch-commit` atomically commits staged records, health
and the collector snapshot cache. Retirement uses the distinct
`records/batch-commit-retire` contract (deploy server support first); old servers
fail before writes, never silently commit a stale snapshot. Nested/outer rollback
also restores staged retirements and tombstone/read overlays.

The collector restores the existing absence policy, not a new inventory cap:
current complete enumeration, at least two complete absences, last listing at
least one hour ago, no host/config binding and no active Job/Repair or domain
runner reservation. At most 64 eligible identities retire per atomic tick;
overflow awaits later complete observations. Fresh, listed, partial, unobserved
and unconfigured-scope identities remain. Unknown lifecycle is never relabeled
from names/churn. CP rechecks work/reservations and listing-timestamp CAS under
its namespace lock. Tombstones and health remain under existing retention; only
empty investigation contexts resolve, in the same transaction as the snapshot.
Unknown-lifecycle history is not compacted. Tests: `test_aurora_store.py` covers
bounded backlog convergence with 1,002 live identities, protections, nested/outer
rollback and unsupported-server failure; `test_runner_retention.py` covers local
absence policy. No approval, provider-budget or retention-policy changes.

Pruning and refresh completion remain unsupported inside an Aurora batch;
requested refreshes and repair verification fail closed before enqueueing or
changing repair state. Legacy refresh requests remain untouched. Pruning after
commit remains supported.

Repair RMW sections retain the old same-host/process serialization boundary via
a bounded, reentrant `flock` beside the state path. Lock failure refuses writes.
This is not a distributed lock: moving an owner's repair writer between hosts
requires quiescing the old writer first; multi-host writers need CP CAS support.

Aurora receipt reads fail closed without falling back to stale SQLite.

## Repair-chat retirement policy

The current core/Aurora realignment removed `session.start_request` and its
`StartOwner` / `StartIntent` / `StartStore` contract. `session.create` plus
`prompt.submit` is NOT a replacement: create deduplication is process-local,
admission receipts address an existing session, and the agent builder has no
per-session/lineage closed toolset pin. A generic repair chat could acquire the
profile's full toolset. Runners must not synthesize receipts or recreate that
ledger privately.

Product disposition: retire the unsupported UI path, rather than silently
weakening its safety contract. Enrollment reports `repair_sessions: false`, no
`repair` capability, and `repair_session_policy: retired`. Authenticated POST
`/v1/repairs` returns 410 `repair_sessions_retired` before any backend/domain
lookup or reservation; unauthenticated callers still receive 403. The Desktop
popover explains the retirement and is disabled. Direct stale UI callbacks also
refuse without REST, RPC, chat creation, prompt submission or opening a stored
repair chat. Opening a pre-cutover chat is not safe merely because its first
turn was restricted: current core cannot guarantee that pin on resume.

Existing reservations, immutable request IDs/aliases, principal/gateway/profile/
epoch/config fences and locks are retained. No retirement migration changes or
releases them. Canonical Aurora repairs refuse both current and historical
legacy receipt reads; stale local state.db is not authority. Non-Aurora legacy
reader compatibility remains only for existing records, not as an advertised
chat creation path. Missing optional readers are resolved before opening the
legacy session DB and never mean absent, completed or cancelled.

Re-enabling requires a separately reviewed supported core contract with durable
owner-keyed create+first-turn deduplication, canonical read-only status,
no replay of claimed/ambiguous requests, and a closed runners/clarify/todo
allowlist enforced on every resume/branch/compression descendant. Port and test
against that actual contract before reverting this policy. Do not enable by
changing a config flag or by restoring only the old Python module.

Supported current persistence entry points are `persistence_assembly.profile_scope`,
`open_persistence(scope)` and `open_persistence_reader(profile_name)`; an explicit
state.db file reader names SQLite even with Aurora selected, so it must not be
used as an Aurora fallback. These APIs do not expose the retired start ledger.
This change therefore does not claim to restore real start/status support.

Regression coverage: `tests/test_repair_api.py`, `tests/test_repairs.py`,
`tests/test_repair_collector.py`, and Desktop `tests/repair.test.mjs` exercise
retirement, retained same-ID reservations, owner refusals, canonical authority,
missing readers, and no replay/open of reserved, claimed or unknown sessions.

## Collector and API deployment

The manifest declares the collector's systemd/launchd service and
`service_restart_safe: true`: it is observe-only, with no request listener to
quiesce. A compatible `hermes-sync` restarts an already-running collector after
changes under `plugins/runners/` arrive, logging `mods-reload: service ... restarted`.
It never starts an uninstalled/stopped collector. Unrelated plugin changes do not
restart it; failed restarts retry on the next sync pass.

Inventory collection does not require the optional legacy session-start receipt
API. The collector opens the canonical owner session store lazily, only when an
active repair needs status. If that reader is unavailable, it logs
`repair_reconciliation_unavailable` on the bounded reconciliation cadence and
continues inventory/independent verification. Reservations remain untouched:
missing code or a missing session store is never an absent or terminal receipt,
and no session is dispatched. Other reconciliation/CP failures still propagate.
`runtime_collector.py --check-core` remains an explicit repair-API compatibility
check; its failure is not by itself evidence that inventory cannot run.

## Canonical scope generation and maintenance

Generate names from current GitHub repository metadata, not a saved inventory's
`full_name`. Stop the collector, then run `scripts/reconcile_scopes.py --config
/path/runners.yaml --runtime /path/runtime.json --state-dir /path/runners` to
dry-run canonical regeneration; add `--apply` for a CAS update. Restart the collector
when finished (including after a failed run). The generator shares its lifetime
lock and persisted provider quota/backoff/crash fences, so it cannot run concurrently.
It resolves repository metadata 301s through exactly
`https://api.github.com/repositories/<numeric-id>`, verifies the returned ID, and
preserves existing scope IDs, bindings and permissions. A repository scope can be
removed only after real metadata 404s on two runs, absence from complete paginated
same-credential organization listings on both runs, at least one hour between
confirmations (configurable via `--confirmation-interval`), and an intervening
bounded collector sweep for the same config/owner: each configured scope must have
been serviced after the first confirmation, with either a successful complete read
or `not_found`. Other failures and local budget deferrals fail closed. This is not
the snapshot-wide inventory freshness flag (a deleted scope necessarily makes
that flag partial); inventory TTL is unchanged. 410s, cached permission
failures, partial listings, stale/changed identities and unconfirmed 404s never
remove a scope. For user-owned repositories, a missing org endpoint additionally
requires verified `User` account metadata before a complete same-credential user
repository listing can supply absence evidence.
Over 25 confirmed removals refuses all removals in that run. Workflow/job-referenced
scopes require coordinated allowlist updates, never automatic rename/removal.

Opt into additions with repeatable `--discover-org example=cred_<opaque-ref>`;
no other owners are enrolled automatically. New IDs retain the enrollment algorithm:
`scope_` plus the first 32 SHA256 hex digits of `repository:<full_name>`. If a
renamed scope already holds that ID, append `:<numeric-repository-id>` to the hash
input for the new scope instead of recycling the existing identity. Credentials
come only from the explicit option; permissions begin `not_checked`. Existing IDs
are never regenerated. The JSON report includes `changes`, `additions`, `removals`,
`pending`, and sanitized `errors`, never credentials. Dry runs leave YAML unchanged
but save confirmation evidence (atomic 0600) and provider budgets. Applied changes
use revision/owner-epoch CAS under the collector lock, with an exact-byte 0600
`.pre-reconcile-*.bak` backup made inside the config writer lock.

The CLI bounds each invocation to 32 wire attempts, repaying shared durable
pacing debt at 300/hour average and reserve 2500. Admission requires the next
slot within 30 seconds and maintenance debt is capped at 384 seconds; this is
not an additional rolling-hour allowance. Advisory timestamps rotate work with a
six-hour minimum revisit, not a full-coverage guarantee. Partial listings never
authorize changes, and no metadata or authorization responses are persisted.

Applies are at least six hours apart and always use fresh responses. Pending
revision-bound deletion proofs defer the whole candidate for at most 24 hours
from the first actual apply deferral in that revision. Fresh confirmation of all
pending deletions releases it early; expiry permits only today's fresh candidate,
never cached changes. Failed/slow collector sweeps can still prevent deletion.
Reports include maintenance deferred work and apply-hold blockers/deadline.
Tests: `tests/test_maintenance_*.py`, `tests/test_scope_reconciliation.py`,
`tests/test_runtime_reconcile.py`, and existing `tests/test_canonical*.py`.
Offline simulation counts measure maintenance transport, not live quota debits.

For unattended Linux use, invoke `scripts/runtime_reconcile.py` with the installed
runtime Python, `-I`, `--core-root`, and the reconcile arguments. It activates the
installed dependency generation, stops the active `hermes-runners-collector.service`,
and restores it in `finally`, including normal maintenance failures. Run it from
a systemd user oneshot with `UMask=0077`, `TimeoutStartSec=1800`, and
`ExecStopPost=/usr/bin/systemctl --user start hermes-runners-collector.service` so a
hard kill or timeout also restores collection. That recovery unit assumes the
collector is intended to remain active: disable the maintenance timer before
intentionally stopping collection. Use an hourly calendar timer, for example
`OnCalendar=*-*-* *:15:00`, so frequent daemon reloads cannot reset its deadline.
Keep org/credential policy only in the host's private unit.
Never run a long maintenance pass under a short-lived interactive tool timeout.

To tolerate future renames without waiting for regeneration, inventory GETs accept
one GitHub numeric repository-ID 301 with the exact original pagination query.
The client never enables HTTP redirects; other hosts, paths, queries, chains,
job reads and mutations cannot use this exception. Every hop consumes the existing
persisted request budget. Transport retains only the validated numeric URL from
301 bodies, never error messages. Tests: `tests/test_canonical*.py`, `tests/test_github.py`.

## Installation

For repair reconciliation, prefer `scripts/install_service.py --install
--hermes-launcher /absolute/hermes --core-root /path/to/hermes-core` (plus the
owner/config arguments below). The installer discovers the interpreter through
`hermes --print-runtime-command`; the isolated worker activates the installed PM
dependency generation, including its process-lifetime lease. It does not run the
full CLI bootstrap, install dependencies, finish source updates or start gateways.
PM activation may recover its publication journal. Re-run installation after a
runtime interpreter replacement; the service pins the discovered executable.
Validate before rollout with that executable:
`/absolute/runtime-python -I scripts/runtime_collector.py --core-root
/path/to/hermes-core --check-core`. This checks activation/imports without runner
config, credentials or collection, and reports sanitized error class/module names.
`--check-core` is a strict legacy compatibility diagnostic, not permission to
re-enable the retired repair-chat product path. On current core it fails closed.

For a separately managed interpreter, install PyYAML, `jsonschema[format]` and
core's status-layer dependencies (including `python-dotenv` and `ruamel.yaml`),
then use `--python /absolute/python --core-root /path/to/hermes-core` instead.
This path does not activate PM dependencies. Both paths load core after the plugin
namespace and fail closed on missing/conflicting core. Test-environment imports
alone do not establish production readiness.
Create a private mode-0600 runtime JSON with `credentials` mapping opaque refs to
`{scope, env_var, key}` broker references (never token values), and `probes` mapping
opaque SSH refs to `{target, spec}`. Credential aliases sharing a provider quota
must use the same `key`. The collector and `reconcile_scopes.py` never hold these
tokens: each broker identity gets a short `token-broker exec` vend that performs the
GETs itself (`BrokerVendGitHub`, ≤200 requests / 240 s / 60 s idle per vend), so for
supervised GitHub user scopes every request is a `github_quota` ledger row (with
`rate_limit_used`) and the shared quota reserve/brake applies. Targets contain hostname, username, identity_file,
known_hosts_file and port; specs contain platform, opaque-ref-to-exact-service
`services`, build_volume and explicit `tools`. Optional `job_repositories` maps
scope IDs to bounded repository allowlists; omitted means no job enrichment.

Linux specs optionally contain `lifecycle_sources`, keyed by an existing opaque
service ref. Trusted provisioning may opt into `intentional_drain` (boolean),
`admission_unit` plus `lane`, `maintenance_marker` (absolute path), `headroom`
(boolean), or `supervisor_log` (absolute path) plus `runner` (exact identity).
These are fixed at provisioning, never accepted from API requests. Checks only
read systemd state, bounded journal output, marker metadata and a bounded log tail.
No new privileges, service writes, admission changes or automatic provisioning
are introduced. Denied/missing sources remain unknown; old probes report configured
checks as not observed until updated. Journal record times are preserved, not
renewed by polling. Disabled/inactive is intentional drain evidence only when
explicitly configured; host-wide disk pressure alone cannot establish a lane hold.

Optional runner `operational_evidence` keeps holds separate from provider
registration and persistent/ephemeral lifecycle. Each source carries observation,
expiry and record timestamps; current holds suppress verified readiness. Old or
unavailable configured checks cannot silently pass. Supervisor withdrawal logs
are historical evidence only, not proof a label is still withdrawn.

Optional `readiness_evidence` exposes existing required/passed/failed/warned
check keys with their host observation timestamps and freshness. Its separate
`hold_explained_failures` subset never masks independent disk/tool/service
failures: a stopped service is explained only by exact-service, current,
explicit intentional disabled/inactive drain evidence. Failed or missing services
remain independent. Unknown required checks remain unknown even on a held runner.
Provider fields cannot supply this projection; unbound runners omit it. See
`contracts/README.md` for client semantics. No extra probes are performed.

Journal checks are deliberately fail-closed, not complete state machines:
`headroom` recognizes waits but has no authoritative clear event; admission
requires a fresh explicit pressure-free record to clear. Opting into these checks
can therefore leave readiness unverified indefinitely after log expiry or while
idle, even when the provider says online. Unknown is never inferred clear from
silence or an unrelated journal line. A stale hold is only last-known, not active.
Do not enable these checks if verified-ready counts are required without an
authoritative clear source. Remote clock skew can also make evidence stale.
Journal checks use only existing read access; denied access remains Not observed.
This feature neither grants journal permissions nor asks the probe to elevate.

Provision a dedicated forced-command SSH identity additively. Install source from
`probes.ssh.render_script` and its interpreter at trusted root-owned non-writable
paths; pin host keys through an independently authenticated route. Restrict keys
with `restrict,command="/usr/bin/python3 -I /trusted/probe.py"`. No PTY, forwarding,
arbitrary shell, environment inspection or credential reads are permitted. Never
reuse an administrative private key as the collector probe identity. Unprovisioned
hosts remain explicitly unavailable; do not infer host health from GitHub status.

Run `scripts/install_service.py --install --python /absolute/python` with required
`--config`, `--runtime`, `--state-dir`, `--owner-gateway-id`, `--owner-profile`, and
`--owner-epoch` arguments. It installs only the user collector unit (systemd or
launchd), not the gateway or runner services. Use `--uninstall` to remove only that
collector. Linux requires an available user manager and linger for logout survival.
The runtime uses an OS lifetime lock, trusted owner arguments, full config fences,
atomic snapshots and durable per-request rate-budget reservations. Config changes
require explicit reconciliation and restart, not silent owner/epoch adoption.

Nominal inventory/host/tool intervals are 30s/60s/15min. Active, discovery and
refresh requests share a persisted fair schedule; quotas can delay freshness.
Coverage never claims complete merely because a tick finished. HTTP/SSH have
bounded subprocess deadlines; partial pagination never replaces last-known rows.
No LLM or notifications run on ticks.

Permission denials (403/404 without quota or secondary-throttle evidence) cool down
only the denied resource. Actual rate limits share the credential quota key.
Cooldown cause and deadline survive collector restart; the API exposes sanitized
error codes and retry delays, and the panel ages the displayed delay from its
observation time. GitHub OS aliases are normalized case-insensitively.

Each runner's provenance records its last actual observation, not the latest
collector attempt. The panel shows this row age separately from the collector
heartbeat. Failed refreshes retain last-known registrations without asserting
fresh readiness or available capacity.

Host provenance uses `source_id=host.resource_id`, including hosts with no bound
registration. Its timestamps come from the actual fixed probe; missing evidence is
unknown, failed probes unavailable, and expired evidence stale. Inspect adds
`job_monitoring` (state/reason_code/observed_at/expires_at) and `observed_jobs` with
bounded provider IDs, status, conclusion, observation times and GitHub links.
These read-only external observations are separate from `jobs`, the dispatched Job
contract: no request/attempt/source identity is fabricated. Rows are filtered by
scope and provider runner ID, capped by history_limit (100), and never fetched on
GET. Empty rows do not imply monitoring is disabled. Older collector snapshots
report unknown configuration; an explicit absent allowlist reports not_configured.
Truncated bounded queries remain configured but identify their partial reason.
Expired job evidence reports unknown/stale_evidence; cooldowns never renew its age.
When any candidate is busy, bounded enrichment queries in-progress runs so newer
queued/completed runs cannot exhaust the budget before active work is inspected.
Recent-only candidates use the bounded unfiltered history query; neither mode
claims exhaustive job history or turns a missing attribution into runner failure.
Within each scope/repository/query, successful job-page reads rotate through the
first 100 returned runs across polls (up to 10 runs and 10 requests per call,
including the run-list request). Pending surviving IDs stay ahead of new arrivals,
even if the last-read run completes. No extra requests or quota exemptions are
introduced. `test_job_rotation.py` covers rotation, churn, failure retry, shared
cycle limits and cursor isolation. Cursors are process-local scheduling hints:
restart resets them, not durable credential budgets. Coverage remains a sample,
not a cumulative history: only the latest poll's rows are exposed. Beyond the first
100 runs or first 100 jobs per run is unobserved; persistent read failures and
budget exhaustion in an earlier allowlisted repository can still prevent later
work. Incomplete results retain their reason (`request_budget`, `cycle_budget`,
`enrichment_truncated`); request/cycle budget results currently show monitoring as
unavailable, while any returned rows remain inspectable. Never infer idleness
from absent job rows.

Dashboard discovery mounts `/api/plugins/runners/v1`: GET `/fleet` (machines and slots for the Desktop panel;
its `gateways` section also carries `events`, the last 24 h of worker lifecycle events read read-only from the
autoscaler's ledger by `fleet.worker_events`, and `events_since`;
see `desktop-plugins/runners/README.md`), GET `/enrollment`, GET
`/inventory`, GET `/runners/{id}`, POST `/refresh`. Enrollment returns the explicit
profile, enrollment flag and observe capabilities without opening the database or
starting a collector. A profile with no runners configuration is not enrolled;
invalid configuration or an unavailable plugin is not silently treated as empty.
During mixed-version deployment only an enrollment HTTP 404 permits a read-only
legacy inventory probe through the same authenticated route and owner checks.
Validated rows remain visible as stale/deployment-pending with actions and ready
capacity disabled until enrollment works. Authorization errors never fall back;
explicitly unenrolled profiles never query inventory.
Other GETs read SQLite only. Refresh queues bounded,
deduplicated asynchronous work. Core gateway authentication plus profile and
same-origin/CSRF fences apply; no standalone unauthenticated fallback exists.
Config parsing is stat-fenced/cached while response freshness and owner checks run
on each request. Deployment acceptance must separately verify live discovery,
authenticated routing, provider-count parity and measured GET p95; unit tests do
not establish live installation. See `dashboard/README.md` for API details.

## Diagnosis-only repair transactions

Repair-chat creation and opening are retired as specified above. Enrollment
never advertises the repair capability; POST `/repairs` returns 410 without a
reservation, and `runners_repair` returns `repair_sessions_retired` without even
opening the backend. Stale clients and old in-process runtimes cannot re-enable
these entry points. No replacement `session.create`/`prompt.submit` is used.

Existing records remain principal-scoped in GET `/repairs` and runner inspect.
GET `/repairs/{id}` requires an authoritative supported reader and fails closed
when absent. Current Aurora repairs cannot use the legacy local ledger for
current or historical revisions. The collector keeps inventory available while
logging bounded reader unavailability; it never dispatches, replays or releases
a reservation because status is unavailable. The old non-Aurora reader remains
only for compatibility with retained records on a core that supplies it.

POST `/repairs/{id}/verify` durably queues bounded independent rechecks. Two distinct
fresh provider cycles, fresh host/service/tool checks and all required capability
observations are necessary for `restored_unverified_build`; no build is claimed.
Forced verification probing stops after five minutes; a new explicit verify key
can reopen that window. Stale/unknown/failed evidence cannot satisfy it.

GET `/maintenance` returns the overlay CAS revision. POST `/maintenance` uses it as
`expected_config_revision` alongside the unchanged expected owner identity.
This overlay has an expiry and reason, silences alerts and excludes ready capacity,
but never drains jobs or alters provider evidence. Staleness stays visible.

The tools `runners_list`, `runners_inspect`, `runners_refresh`, `runners_repair` and
`runners_verify` use these domain services. `runners_repair` is a retired refusal-only entry; verify requires the actual
owning gateway runtime session and unsupported CLI/isolated runtimes fail explicitly.
There are no authorized restarts, cleanup, job cancellation or signing operations;
the only mutation path is the broker-guarded canary `service_start` below.
The separate repair ledger is additive and bounded to 100 active reservations and
10,000 audit/idempotency requests. It fails closed when full rather than forgetting
an ambiguous request. Generic Store retention does not prune this ledger.

## Verifying a relayed approval (`runners_receipt`)

A repair chat cannot treat "David approved it" in a message as evidence. `runners_receipt{repair_id, operation_id}`
is a read-only lookup of the recorded decision in the action store (read-only SQLite connection, same owner
profile). It returns `verified=true` only when the operation is `effect=approve` with `executionAuthorized=true`,
its frozen scope is complete and names this repair's subject (runner id, service ref or runner display name, whole
token) in the granting part of the scope (the text before its Limits/Exclusions/Consequences headings, plus the
approve outcome); a subject named only under Exclusions is refused. The request must not be withdrawn, cancelled or
superseded, still be at the recorded revision, and the receipt at most 14 days old. It then lists `authorized_operations`: `diagnose` always, `service_start` only if the granting text contains a
non-negated start/recover phrase (it is not tied to a particular sentence; the request's structured exclusions/limits
and the Limits/Exclusions/Consequences sections can only restrict). Declined/revised decisions, other subjects, unknown or malformed operation ids
and a relay without a receipt are refused. It cannot create or consume a decision. It is advisory: the repair brief
tells the chat to act only on `verified=true`, but `runners_operate` does not itself demand a receipt. The hard limits
are unchanged and enforced by the broker (policy-listed canary unit, stopped-only `service_start`, no sibling targets).

## Guarded management operations (broker)

`runners_operate` is the only management entry point a repair session gets. It forwards
`{operation, target_id, repair_id}` for the active repair's own bound service to the
management broker over `/run/hermes-runners-broker/manage.sock`. It never runs a shell.
The broker (`broker/server.py`, engine in `operations.py`, credential bridge in
`credentials.py`) runs as its own OS identity `hermes-runners-broker` from a root-owned
copy of the code (`templates/broker.service`). Policy lives at
`/etc/hermes-runners-broker/policy.json` (root-owned, not agent-writable) and credentials
in `/etc/hermes-runners-broker/credentials` (broker-owned 0700/0600). Peers are
authenticated by kernel `SO_PEERCRED` uid against the policy's client list.

GitHub access uses a dedicated, broker-only GitHub App (Administration:read + Metadata:read,
installed on the one repo). The only credential file is that App's private key
(`credentials/cred_<hex>`, broker-owned 0600, PEM; a group/world-readable or wrongly owned file is
refused). Each policy `github` block carries `app_id`. The broker signs a short-lived JWT, looks up the
repo installation, and mints an installation token with `repositories=[<repo>]`,
`permissions={administration: read}`; it refuses a token that comes back broader. Tokens are cached
in memory until 5 minutes before expiry. There is no static-token path: a mint failure surfaces as an
explicit `app_*` error (diagnose `github.error`, refusal detail) and nothing else is tried. `diagnose`
reports fresh runner activity and every audit record carries `token_source` (`app_installation`).

Enforced on every request:

- strict schema: unknown fields (`command`, `argv`, `unit`, ...) and non-opaque IDs are refused.
  Unit names and argv come only from policy.
- operation allowlist: `diagnose` (read-only) and `service_start`. Mutation is allowed only on
  policy targets marked `canary` and only when `management_operations` is true in broker policy.
  The plugin flag of the same name gates the tool as well. The observe-only collector keeps
  running with that flag on (it never calls the broker); it still refuses `dispatch` and
  `workspace_jobs`.
- host and service identity: the request host must equal the broker host. The unit's `Id`,
  `FragmentPath` and description fingerprint must match the provisioned service.
- the repair subject only: sibling services are refused, and there are no batch, reboot or
  host verbs.
- `service_start` runs only on a stopped unit. It needs no `Runner.Worker` in the unit cgroup
  or runner root, and a fresh (at most 30 s) GitHub runner GET that is not busy. Any
  busy/unknown/stale activity refuses. A non-blocking host-scoped flock and a 120 s cooldown
  apply. The broker then reads the unit back and reports `control_plane_started` /
  `restored_unverified_build`, never build health.
- restart/drain/quiesce of a running listener stay disabled
  (`restart_disabled_no_safe_quiesce`). GitHub has no per-runner stop-assignment API, SIGTERM
  races assignment, and label removal does not stop default-label jobs.
- install, upgrade, unregister, cache deletion, job cancellation and signing changes are
  refused with `separate_explicit_approval_required`. The broker holds no approval authority,
  so a supplied approval is `approval_invalid`.
- diagnostic and evidence text is returned as `{"trust": "untrusted_data"}` and never widens
  authority.

`broker/authorization.py` generates the polkit rule that grants the broker user only `start`
on listed canary units. With no canary listed, it grants nothing. It also provides the
install boundary check and the forced-command probe key line. The workflow-facing
execution-claim API is a separate service (`broker/claims.py`, below); `server.ROUTES`
serves only `management`.

Limitation: on a host where the agent's Unix user has passwordless sudo, OS separation
protects credentials and policy from the unprivileged agent but cannot stop a root-capable
agent. Mutation safety is then only as strong as that session's tool boundary.

## Workflow dispatch and execution claims

`GET /v1/workflows`, `POST /v1/jobs`, `GET /v1/jobs/{id}` and the `runners_run` (toolset
`runners_dispatch`, so pinned repair chats cannot dispatch) / `runners_job` tools share
`jobs.JobDomain`. GitHub stays the scheduler; nothing is ever built on the gateway.

- Allowlist: `runners.yaml` `allowed_workflows` (opaque IDs only). The private
  `$HERMES_HOME/runners-dispatch.json` maps each ID to repository, workflow file, trusted ref,
  runner labels, offline policy and named inputs. Clients never send names, refs or URLs.
- Gates, in order: `features.dispatch` and the workflow's `dispatch_enabled`; typed inputs
  (duplicate/unknown/unsafe values refused); per-principal rate limit; idempotency (same key +
  payload returns the same job; another payload is `idempotency_conflict`); claim broker
  reachable (owner socket + runner-facing health); a recorded successful claim from that
  workflow within `reachability_max_age_seconds` (runners proved they can reach and
  authenticate to the broker); an eligible online runner (else `no_eligible_runner_online`,
  rejected or queued per workflow, never a local fallback); source SHA reachable from the
  trusted ref, which must be protected.
- The intent (fresh `request_id`) is persisted and registered with the claim broker before
  GitHub is called. `request_id` and `source_sha` are workflow inputs and the run-name carries
  `[request_id]`. A timeout/reset/5xx after sending is `unknown_outcome`: reconcile by request
  ID, never resubmit. Several runs for one request bind to the broker's claim holder.
- Every api.github.com call (branch/compare checks, the dispatch POST, run/job/artifact reads)
  runs inside a `token-broker exec` vend with reason `Dispatch runner jobs` (`BrokerVendGitHub.api`,
  method and path allowlisted on both sides), so each is a `github_quota` ledger row. Only the
  credential-free artifact download from the redirect's storage host runs in-process.
- `GET /jobs/{id}` is cached and schedules one background reconcile: exact run id, attempt,
  job id and assigned runner, workflow-ref SHA (`head_sha`) kept distinct from the checked-out
  source SHA. Explicit retry (`JobDomain.retry`) is a new request; GitHub re-runs cannot claim.
- Artifacts (`<prefix><request_id>`) are downloaded only after completion: provider digest
  must match, the zip is extracted with traversal/symlink/size/count limits, and
  `provenance.json` must bind request, source SHA, run, attempt and every file's sha256.
  Expired artifacts are reported, never rebuilt.
- Canary mode (`submit(..., canary=True)`) exists only for in-process owner scripts and only
  for workflows marked `canary`; it is how the first runner-reachability proof is produced
  while `features.dispatch` is still false. REST and tools cannot reach it.

`broker/claims.py` runs as its own identity `hermes-runners-claims`
(`templates/claims.service`), stdlib only, no management or GitHub credentials. Owner side:
`/run/hermes-runners-claims/intent.sock` (`SO_PEERCRED` uid allowlist) for
register/status/reachability. Workflow side: `POST /v1/claims` on the tailnet address with a
GitHub Actions OIDC token. It verifies RS256 against the issuer JWKS (no other algorithms or
header keys), issuer, audience, expiry/nbf/iat with 60 s skew and 1 h maximum lifetime,
repository, `workflow_ref`/`job_workflow_ref` = policy workflow at the trusted ref, `ref`,
`event_name=workflow_dispatch`, `runner_environment=self-hosted`, and that the body's request
ID and source SHA equal the registered intent. The first run/attempt wins atomically; the
same run and attempt get the same grant again (lost response); re-run attempts and other runs
are refused forever (no lease expiry or takeover). Rate limits per source and globally.

## Boundaries

- `models.validate(definition, value)` validates the Phase A JSON Schema with format
  checks and returns detached data. Errors do not echo submitted values.
- `models.runner_id(provider, endpoint, scope_id, provider_runner_id)` supplies a
  deterministic handle for new enrollments. Preserve pre-enrolled IDs/bindings;
  never remint existing IDs or merge registrations by display name.
- `config.loads/normalize` inserts safe defaults and checks duplicate IDs, YAML
  keys, references, workflows and owner consistency. Missing/malformed config is
  an explicit error, never an empty fleet. ConfigFile updates use flock, revision
  CAS, fsync and atomic replacement. This is a cooperating-writer boundary.
- Config is declarative: observed permission/management/capacity claims must be
  unknown, not asserted current. Historical enrollment evidence must be imported
  separately and authenticated by the collector; binding_for returns an
  UNVERIFIED declaration, not authority. Do not copy old observation IDs as proof.
- `Store()` defaults to `$HERMES_HOME/runners/state.sqlite` (otherwise ~/.hermes).
  Explicit paths support tests. Connections are thread-affine. WAL, FULL sync,
  nested transactions, backup-before-migration and future-writer refusal are used.
  Schema v1 adds generic validated records, tombstones and reducer state. Schema v2
  adds the `runner_entity` index (kind, `json_extract(payload,'$.entity_id')`,
  updated_at) behind runner detail and repair context reads, and resolves duplicate
  empty investigation incidents left by v1 collectors (newest per entity, any a repair
  names, and any with transitions stay open; resolved ones keep their last-put
  updated_at, so retention and newest-first order are unchanged). The one-time v1->v2 migration took
  ~6.5 min on a 2.8 GB store, backup included.
- `put/get/list/active`, `retire_runner`, `prune` manage data. `list` caps at its
  limit; `active(kind)` is unbounded. The collector runs `prune` at most hourly with the config's
  `retention` block. Defaults retain raw observations 2 days (each expires minutes after collection;
  capped by `observations_days`), transitions and resolved incidents 30 days (`observations_days`),
  resolved empty `investigation` contexts no Repair names 1 day; terminal job/repair audit 90 days;
  tombstones 30 days. CP's prune pass also retires unbound elastic registrations
  (`blacksmith*`, `nsc-*`, `*-i-*`) whose last put and last positive health sighting
  are both more than one hour old, including starved scopes with no confirmed
  absence. Fixed-name machines, host-bound runners and active Job/Repair or repair
  reservations are preserved. Retirement uses the existing namespace writer lock
  in batches of at most 1,000 (up to 100 batches/pass); tombstones prevent relisting.
  Other active records never expire. Ephemeral/JIT retirement compacts
  observations; audit is independent. Retention uses last write time: collectors
  must not rewrite unchanged observations just to refresh timestamps.
- Absence retirement is the collector's only automatic `retire_runner` call. A runner
  is retired when its scope's enumeration this cycle is complete and omits it, its
  health is `missing` (absent from at least 2 complete enumerations), it was last
  listed (its last put) more than `collector.RETIRE_AFTER` (1 h) ago, it has no
  `host_id` or config binding, and no active Job or Repair names it. Its empty
  investigation context is resolved with it. Ephemeral CI VMs register a new runner
  per job, and without this policy the store kept every one of them. A retired id is
  never re-put; GitHub never reuses runner ids, so a listing for one is skipped
  instead of failing the tick. CP elastic TTL pruning also deletes Runner rows.
  The collector reads
  runners with the unbounded `active('Runner')`, never the capped `list()`.
- `save_health/load_health` persist pure reducer State across collector restarts.
  Commit the reducer state and related observations in one outer transaction.

## Health integration

`advance(State, Sample, now=epoch_seconds, policy=Policy(), healthy=bool)` consumes
one new collection cycle. `complete=True` is allowed only after all scope pages
succeed and unique registration count matches provider total. For absent runners
pass registration=None. Errors/partial results break confirmation streaks without
rewriting last-known registration/activity. Pass healthy=False for independently
failed required checks so online status alone cannot close an incident.

`project(state, now=..., checks=Checks(...), host_at=..., ...)` never changes evidence
or timestamps. Checks must be independently verified, not loaded from config.
Policy supports inventory/host TTL and offline confirmation interval. Disk thresholds
are supplied to disk_state, including per-host overrides. Freshness expires strictly
after TTL (defaults 120s/180s); offline confirmation needs two samples spanning 30s.
Maintenance overlays health and excludes readiness; it never drains a runner.
Busy is activity, not failure. Explicit failed checks may make a busy registration
unavailable while preserving its activity. Failed builds and duration alone do not
imply runner failure. Scope errors remain scope errors, not runner outages.

`fleet` prevents an all-healthy verdict for partial/empty/error/stale evidence.
`capacity` distinguishes declared advisory limits from actual enforced admission;
unknown free capacity is None, never a sum of idle registrations. These are internal
projections, not yet API response serializers.

## Tests

From repository root:

    uv run --no-cache --with pytest --with pyyaml --with fastapi --with httpx --with 'jsonschema[format]' python -m pytest -q -p no:cacheprovider plugins/runners/tests plugins/runners/contracts

All tests are offline, use fictional fixtures and injected clocks, and do not
resolve credentials or dispatch work. Deployment must provide PyYAML and jsonschema;
plugin import itself does not load those optional validation dependencies.

### Retired SQLite ledger paths under Aurora primary

Live runner selection reads PRIMARY from `aurora-cp.env` as well as environment
and `.env`. Primary live `runners/state.sqlite` calls require CP credentials and
cannot opt back into SQLite via `HERMES_AURORA_RUNNERS=0`. Explicit scratch paths
keep the local fixture backend. Runner records remain on `aux_runner_records`;
this change does not copy historical SQLite runner records into it.

The fleet lifecycle timeline reads live `state/worker-scaler.db` through the
`worker_scaler` CP schema using `compute-rentals/pg_bridge.py`, even when the
retired SQLite file no longer exists. CP errors yield an empty timeline, never
stale SQLite events. Install compute-rentals alongside runners for this helper.
