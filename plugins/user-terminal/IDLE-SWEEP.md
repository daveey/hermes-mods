# Final-job idle sweep

`sweep_jobs` keeps bounded, process-local hints for proven final, no-work jobs.
It never caches an attempted reconciliation as success.

## Authority and observation

CP card completion is authorized only by the typed enrollment/result contract in
[CLOSED-ASKS.md](CLOSED-ASKS.md). A CP owner without a local board path is NOT a
no-action proof. A historical SQLite path cannot settle remote work either: CP
owners bypass local board observers and retry the typed authority path. Saved
terminal enrollment is never memoized using SQLite stat/data_version. Unsupported
or unbound completion refuses; it does not become a healthy empty result.

Historical local-board jobs retain a read-only no-work filter. This filter can
observe a terminal/unblocked/missing card or an existing audit comment; it cannot
write a card, release a hold or infer enrollment from prose. A later block causes
reinspection and explicit refusal of unbound completion, not legacy SQL mutation.
Positive result publication is separately proved against real CP/PostgreSQL,
including owner metadata arriving after a file-only no-action proof.

A final session is eligible only with a readable completion receipt whose status
is `admitted` or `missing`. Pending/backoff records and delivery attempts are not
receipts. Other decoded final owners (absent, relayed, unknown, card without task
identity) can be proven no-action from their job files. A card without a database
but with task identity is not in this category. Malformed inputs retain the quiet
retry pass, never a memoized fallback. Nonfinal clocks/process checks always run.

## Cache and observer fences

The key is captured BEFORE successful inspection: status, meta, legacy owner,
final result, attachment and completion sidecar file signatures, plus applicable
local-board DB/WAL signatures and `PRAGMA data_version`. File identity, size,
nanosecond mtime and ctime participate. Unchanged file signatures alone do not
prove that a WAL commit was unpublished or that a prior decision is current.
Each board is observed once per pass; interleaved writes invalidate the next pass.

Observers are query-only, have no open transaction, are serialized across sweep
threads and carry a process-local generation number. Current core opens retained
readers through public `hermes_cli.plugin_session.connect_tracked_readonly`.
Its real SQLite connection is thread-affine: a bounded per-observer owner thread
opens, queries, fetches and closes it. Only materialized rows cross threads;
retirement synchronously waits for the actual close and owner-thread exit, which
releases byte-probe tracking. No private opener or import exemption is needed.
The plugin
compares SHM identity before reuse, retiring readers stranded on deleted sidecars.
Current core has no public board reader-cache recovery registry: tests explicitly
retire the plugin reader before a core reconnect and separately prove polled SHM
recovery. They do not claim a core connect automatically evicts it. A borrowed
observer's eviction refuses immediately with typed `DeletedWalGeneration`.
Older cores exposing the former registry keep that optional integration; cores
without it use SHM checks. Neither branch imports a persistence backend directly.

Limits are 4,096 final-job hints and 32 board observers. Eviction closes its
connection and may add inspection, never suppress work. There is no persistent
cache. Removed jobs are pruned; missing roots are not created; `skip` is absolute.
Steady eligible hits do not read text, mkdir or open a SQLite connection. Concurrent
sweeps coalesce while one sweep runs. Enumeration uses one `os.scandir` and cached
path strings, but every relevant state-file signature is observed each pass.

## Tests

`test_idle_sweep.py` preserves all original cases: inspection counts, each input
file, real WAL late-block visibility, frozen-stat/data_version control, interleaved
mutation, failure retry, process/clock checks, missing/replaced stores, cross-thread
query-only observers, session delivery/receipts, deleted jobs and skip. SQLite
mutation assertions are now explicit unsupported/no-write controls, paired with
real typed CP positives in `test_idle_sweep_owners.py` and `test_completed_jobs.py`.

`test_idle_sweep_generation.py` retains actual WAL/SHM unlink and Linux `/proc`
evidence, retirement before core reconnect, polled new-generation observation,
borrowed-reader refusal without waiting, registry-absent fallback, relative skip
and quiet malformed files. No retired-module import skip hides these assertions.
`test_idle_sweep_busy.py` retains typed/native contention retry and real-error
logging. `test_idle_sweep_owners.py` retains all owner/status parameterizations,
no-I/O/no-action controls, late owner metadata, corrupt files and mixed corpora;
late typed enrollment/receipt positives use an authenticated disposable CP.
`test_idle_sweep_paths.py` pins enumeration and state-file signature coverage.

Run the whole canonical suite with an explicit immutable core checkout:

    HERMES_MODS_PYTHON=python3.14 UT_TEST_CP_SOURCE=<immutable-cp> scripts/test-all --hermes-core <immutable-core> --exact -k plugins/user-terminal

Also run `--no-core --exact`. CP cases require PostgreSQL server tools and a CP
package/runtime as described in CLOSED-ASKS.md; missing infrastructure is an error,
not an optional success. No live board, session, terminal or service is used.
Standalone watchdog fixtures verify their selected interpreter and explicit core
lookup separately from an installed production launcher's dependency setup.
