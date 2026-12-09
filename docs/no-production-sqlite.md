# No production SQLite

Required invariant: production plugins and tools must not import or open a SQLite
engine, and CP refusal, outage, missing credentials, legacy flags or an explicit
local pathname must never restore a local store. Existing Aurora CP request,
namespace and transaction behavior remains the production path.

Suggested mechanism: `python3 scripts/check_sqlite.py` inventories tracked Python,
shell, JavaScript, TypeScript and recognized extensionless executables. The CI
workflow `No production SQLite` runs this whole-tree guard and its positive and
negative controls. It follows the guard introduced in the control-plane repository
in PR 525. This repository has no production-file exceptions: the policy admits
only reviewed test locations. New local source must be staged before it is part
of a local `git ls-files` scan. CI scans the committed candidate.

The scanner catches ordinary and aliased engine imports, literal dynamic imports,
literal subprocess/CLI invocations, and common alternative engine packages.
Malformed Python and unsupported literal shell grammars fail closed. It is a
regression guard, not a sandbox or proof of whole-program computed-import flow.
Non-Python sources use conservative textual matching outside comment-only lines.

## Retirement behavior

Inbox, Slack workspace, compute rentals, merge queues, throughput and account
selection use their existing Aurora adapters. Local session/board readers,
replica-based fleet classification and retained SQLite observers are retired.
Legacy compatibility entry points refuse instead of reopening files. The old
standalone claim ledger and local receipt verifier cannot authorize work; their
local implementation is removed. Local history diagnostics, corpus mining and
recurring-state SQLite harvest refuse explicitly rather than fabricating empty
successful output. Current CP endpoints and explicit `record` remain the relevant
sources/operations.

Test-only reference stores may still use SQLite for fixtures. They are dependency
injections, not production path exceptions or environment opt-outs. Storage
admission and CP-outage tests must not install those reference backends.

Run the behavior controls with:

    python3 -m unittest discover -s tests -p 'test_sqlite*.py' -v
    python3 scripts/check_sqlite.py

## Maintaining the tests

Keep active business/security reducers under test through an explicit canonical
service fixture. A temporary filename alone is not a supported storage backend:
production must reject it unless the test injects the remote boundary. Keep
routing, credentials and outage controls outside that fixture, with an engine
open veto and populated stale files where useful.

When an entire local-only operation is retired (for example, historical harvest
or the standalone claim ledger), replace its obsolete success expectations with
no-authority/no-mutation controls. Continue exercising surviving algorithms
separately: JWT signature/time validation, rate windows, current record/prune
logic, and CP lifecycle grace decisions must not disappear with the old engine.
Do not report reference-service tests as real CP integration or deployment proof.

A reference CP service shared with background dashboard threads must serialize
shutdown with requests. Closing its fixture SQL connection while a request owns
a cursor can crash the interpreter, not just fail the test. Benchmark client
thread CPU separately from the reference server's reducer/hash work; preserve the
original budget, and obtain any required hardware evidence independently.

Passing the source guard is not evidence of runtime deployment, historical parity,
absence of open descriptors, or independent review. The card's landing acceptance
also requires affected suites, exact-head independent review, green CI, normal
merge and a verified pull on the deployment host. Historical backfill and passive
soaks are intentionally not required for this slice.
