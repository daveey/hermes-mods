# Local read lifetime

Local board readers are read-only and bounded. They reuse successful results
while the database identity, WAL index and connection-relative data version
remain current. The idle timer and plugin unload retire ongoing ownership of
these connections. A failed read is retried on the next pass.

A proof pass shares short-lived transcript connections and a typed lineage
reader. The lineage reader's context belongs to the pass's exit stack and stays
open through repeated lookups, including when the pass exits with an error.

`tests/test_idle_reads.py` and `tests/test_reader_bound.py` exercise reader
lifetime. `tests/test_lineage_readonly.py` exercises lineage lookup and cleanup.
