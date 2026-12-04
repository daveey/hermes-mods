# Terminal completion delivery on typed core

Current limitation: new structural CP asks refuse BEFORE hold creation because
the public core has no idempotent creation / exact request-witness recovery /
witness-scoped nonexecuting compensation contract. See README.md. Descriptions
below of the earlier private-dispatch experiment and its positive flow tests
are engineering history, NOT a qualified current handler path. Those positive
tests remain unchanged and may fail; safe refusal is not behavior parity. Native
Mac qualification belongs to the parent integration owner, not this Linux gate.


## Qualification

This migration is not an all-green compatibility result. The supported production
paths use public typed repositories on core 44f050bea1d2984853d445e5c8e3259e9246185b.
The retained canonical legacy local-card fixture suites still need porting;
no tests are skipped or schemas restored to hide that gap. Source-only evidence
is not deployment, activation, a model turn, or permission to release a live hold.

## Session delivery

- Gateway-owned sessions retain the existing gateway authority and automation
  FIFO, source authorization, epoch, drain and frozen-text CAS checks. Cold
  adopted history restores its existing local receipt, not a new authority.
- Exact scoped reads use `authority.persistence` or
  `open_persistence_reader(Path(job_home))`. Missing is terminal only after a
  successful session read. Unavailable stores remain pending.
- Unrouted inline sessions use `store.completions.capabilities()` and, only when
  supported, a writable handle on the same public profile scope. The producer
  calls `completions.admit(session_id=..., producer_id=..., payload=...)`, then
  `get(producer_id=...)`. It checks the exact receipt, profile, physical session,
  conversation, producer identity and canonical payload digest before saving a
  local admission marker. This means queued, not executed or answered.
- The CP must already have a registered real inline runtime. The plugin never
  registers a viewer, steals a lease, creates an epoch, adopts unbound history,
  injects synthetic human input or executes an inline callback. Missing/expired
  ownership refuses. SQLite/in-memory refuse the CP-only capability explicitly.
- A real embedding runtime can use core's public `InlineCompletionConsumer` with
  a structured receipt-keyed callback. It owns registration/renewal, durable
  claim/ACK custody and queue polling. This plugin does not activate that runtime.
- Frozen outbox identity is `["user-terminal", job_id, "final"]`; retry returns
  the same immutable receipt. Payload changes conflict. Pending errors retain
  bounded per-job backoff. Files are mode0600, fsynced, renamed and directory-fsynced.

## Card delivery

See [CLOSED-ASKS.md](CLOSED-ASKS.md). Card mutation is the CP's atomic
`completions.reconcile_terminal`, never a local SQL update, broad hold clear,
substring classifier, or separate comment plus unblock. Explicit enrollment is
required while the job/hold attachment is pending; old unbound final jobs refuse.

## Tests

Whole canonical commands (no diagnostic exclusions):

    scripts/test-all --hermes-core /absolute/core --exact -k plugins/user-terminal
    scripts/test-all --no-core --exact -k plugins/user-terminal

`tests/test_session_completion.py`, `tests/test_native_completion.py`,
`tests/test_legacy_completion.py`, `tests/test_admission_reads.py`,
`tests/test_typed_custody.py` and `tests/test_typed_refusals.py` retain the real
SQLite/gateway controls. They do not prove that CP-only inline authority exists on
SQLite. Inline positives use an explicitly registered real CP consumer and
retain separate unsupported SQLite controls, not a fabricated runtime.

`tests/test_cp_proof.py` and `tests/test_cp_card_lifecycle.py` are collected in the
canonical suite. Their fixture starts a private authenticated loopback CP and
fresh disposable PostgreSQL cluster, with reaper/vetter disabled. It accepts no
production endpoint or existing database. Install PostgreSQL server tools and the
CP package, or set `UT_TEST_CP_SOURCE` to an immutable CP checkout with its own
`.venv`. Missing infrastructure fails; it is not an opt-in skip. The tested CP pin
is `9c482093cc25c089e4aeb49efb7c4505bc479f71`.

These tests cover public typed producer-to-route-to-PG-to-runtime consumption,
concurrent exact admission, payload conflict, no messages or epochs, cold consumer
journal recovery, five terminal outcomes, explicit nullable CAS, new-run/new-ask
refusal, readback retries, descendant fences, scoped coherent observations,
authenticated current-run attachment/transfer, expiry and stale-witness conservation.
The real structural ask/result flow uses explicit host enrollment. No window or
product command executes. Test-only fault injection patches concrete backend
methods; production has no alternate/fake authority. See CLOSED-ASKS.md for the
still-red positive multi-run acceptance and unported legacy-card errors; focused
passing controls do not qualify the full plugin.
