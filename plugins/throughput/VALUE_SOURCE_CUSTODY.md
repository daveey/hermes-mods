# Historical value source generations (protocol 1)

This operator preserves a complete original SQLite bundle independently of the
current operational CP value ledger. It never imports historical events, credits
old scores, overwrites CP items, changes primary flags, stops services or moves a
source. The existing `migrate_aux_sqlite.py --store value` divergent-item refusal
is unchanged. Do not run that importer to bypass a conflict.

## Contract

`preserve_value_source.py` fingerprints/reads/fingerprints the main DB, WAL, SHM
and journal, including explicit absence. Only disposable copies are opened using
SQLite. Original bytes (including SHM) are retained; copied SHM is removed only
from the disposable recovery copy. A changing source refuses before upload.
The main SHA256 must equal the operator-approved original hash.

The generation is a SHA256 of ASCII canonical JSON containing physical source
identity, bundle file sizes/hashes, complete table/column/rowid inventories, exact
SQLite storage-class-tagged cells and table/key/content hashes. TEXT is raw
base64 bytes, separately tagged from BLOB; NULL, empty TEXT, empty BLOB, integers
and IEEE reals remain distinct. NUL and invalid UTF8 keys/content are preserved
without PostgreSQL TEXT/JSONB projection. Unknown ordinary tables/columns are
included. Virtual tables, shadowed rowid, WITHOUT ROWID and unreadable/corrupt
schemas refuse; do not waive missing custody if encountered. Protocol codec is
mirrored byte-for-byte in CP `value_generation_codec.py`.

CP reconstructs every row and digest from the uploaded original bytes before any
write. Custody lives outside SQL-bridge authority in an insert-only schema, with
UPDATE/DELETE/TRUNCATE refusal. Same generation + identical payload is idempotent;
conflicting receipts refuse. Dry-run rehearses real insertion and complete
server readback, then rolls back. Commit additionally downloads the full original
bundle and full document and compares every byte/cell locally. A failed readback
is failure, not a successful preservation receipt; retries never mutate live rows.
The default bundle limit is 32 MiB. Sources exceeding it refuse, not truncate.

The private receipt includes counts/hashes and a consistent read-only snapshot
comparison against current CP. It explicitly says `operational_parity=false`,
`historical_events_credited=false`, `operational_imported_rows=0`, and
`retirement_authorized=false`. Equal means strict storage-class equality; it is
not a claim of value/event causality. Unsupported operational identities/schema
are counted separately; their complete raw rows still exist in custody. Comparison
can become stale immediately under current writers; it never authorizes imports.

## Operator (only the migration owner may execute against production)

Prerequisites: both support PRs merged with exact-head CI and independent source
review; normal CP migration/deployment through its owner; verify installed source
revisions and endpoint availability. No ad-hoc service restarts. Preserve the
existing protected evidence bundle; never publish original rows or readback JSON.
Use the actual original source path, not a copied file whose device/inode differs.
Use a stable source ID for retries. Set HASH to the approved original main SHA256,
HOME to its physical Hermes home, SOURCE to its original value.sqlite, MODS to the
verified installed mods checkout, and RECEIPTS to an existing private directory.

    python3 "$MODS/plugins/throughput/preserve_value_source.py" \
      --home "$HOME" --source "$SOURCE" --source-id "$SOURCE_ID" \
      --expect-main-sha256 "$HASH" --receipt "$RECEIPTS/value-dry-run.json"

Inspect the dry-run private receipt. It must show `committed=false`, all expected
source counts/hashes and no operational writes. Then:

    python3 "$MODS/plugins/throughput/preserve_value_source.py" \
      --home "$HOME" --source "$SOURCE" --source-id "$SOURCE_ID" \
      --expect-main-sha256 "$HASH" --receipt "$RECEIPTS/value-commit.json" --commit

Receipt output is created exclusively, mode 0600, before upload; it never
replaces an earlier receipt. Use a new receipt path on retry. Require
`committed=true` and `full_readback_verified=true`. Lost responses are retryable;
a failed/empty receipt is not authorization. Neither command changes the source.
If the source changes after capture, this receipt covers the historical generation
only: preserve the newer generation separately, never reinterpret the old receipt.

## Reconciliation and retirement boundary

Current CP remains the sole operational authority. Divergent and missing source
history remains complete, queryable/downloadable historical custody, uncredited
in the operational ledger. No old delta is appended, even for a currently absent
item; no archive-only row is called operational parity. This is the safe
reconciliation outcome, not value retirement completion or a historical-credit
policy decision. Any later operational merge needs separately reviewed per-item
causality, exact settled-value/event-sum reconciliation and current-writer exclusion.

The parent migration owner must still verify complete original-generation bytes,
all original keys/content, installed runtime no-SQLite/dead-CP refusal, zero live
holders, any late generations and source stability before deciding quarantine.
A custody receipt alone does not authorize deletion, source moving or final
retirement. Independent selection/pacing/series may proceed under their own gates.

## Tests

`tests/test_value_generation.py` proves source non-mutation, raw invalid UTF8/NUL,
exact hashes, source-change refusal, approved-hash refusal before POST, and complete
readback corruption refusal. CP `tests/test_value_source_custody.py` uses disposable
PostgreSQL and the actual ASGI app for rolled-back rehearsal, committed retry,
full byte/row readback, WAL recovery, strict comparison, immutable SQL controls,
bridge isolation, auth and concurrent current writers. With `B5_MODS_SOURCE` set
to a local mods checkout it exercises the unchanged old importer against a real
divergent CP fixture (expected causal refusal), then this operator against the
same CP/PG (success without any operational mutation). No test needs live Aurora.
