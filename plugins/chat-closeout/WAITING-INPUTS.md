# Local waiting inputs

The diagnostic waiting pass combines the pending ledger's settlement fields,
the local board list and committed revisions, and each chat lineage's transcript
watermark. Board revisions are process-local. The pass recomputes settlement
when board contents move and reuses a row's result only when its own card values
and transcript evidence agree.

An unreadable input invalidates reuse. The light card reader includes the
structured human request because settlement depends on that evidence.

Tests in `tests/test_waiting_inputs.py` cover invalidation and transcript updates.
`tests/test_light_read.py` checks that the full and light reads agree.
