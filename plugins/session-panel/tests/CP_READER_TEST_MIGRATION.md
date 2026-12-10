# SQLite-reader test retirement / CP replacements

Core is unchanged. The final normal-reader regression also repairs preservation
of bounded CP events through older core translators, without an extra CP read.
Optional-core fixtures skip only when their
core modules are absent, matching the existing portable/core CI split. No xfails
or production/CI acceptance exemptions were added.

## Genuinely retired implementation contracts

`test_core_readers.py` removed the following deleted local reader contracts:

- `test_changed_cards_reports_cards_with_new_events_and_their_chat`
- `test_semantic_board_changes_include_unevented_writes_and_new_subscribers`
- `test_semantic_cursor_idle_has_no_db_opens`
- `test_semantic_cursor_source_removal_invalidates_old_membership`
- `test_each_thread_reads_on_its_own_connection_and_a_replaced_file_is_reopened`
- `test_release_closes_this_threads_connections`
- `test_a_board_whose_wal_files_were_removed_by_the_last_writer_still_opens`
- `test_card_detail_reads_only_the_newest_events_and_latest_run`
- `test_card_detail_counts_failed_runs_for_the_panel`
- `test_done_stats_remapping_has_linear_id_reads`
- `test_done_stats_duplicate_ids_preserve_first_match`

These exercised local event/file cursors, SQLite connection ownership/reopening,
SQL LIMIT shape, local failed-run aggregation, and deleted `_with_run_stats`
remapping. The duplicate-ID test had three parameter cases. No CP implementation
of these local mechanisms is asserted or copied into fixtures.

The unused `EmptyBoardTemplate` fixtures and their three schema-copy tests are
also retired: current core explicitly refuses local board initialization/opening.
`test_board_template.py` now checks all four retired path entrypoints against
fresh and existing destinations, forbids SQLite opens, verifies no file creation
or mutation, and ensures the panel fixture no longer exposes a schema factory.
Reader isolation/translation remains covered by CP tests below; no local schema
is recreated solely to keep obsolete fixture tests running.

Also retired: all three `test_pass_stamps.py` file-stat/replacement tests;
`test_wal_commit_hint.py::test_commit_visibility_invalidates_even_when_file_stat_is_unchanged`;
`test_reader_batch.py::test_batch_card_memo_invalidates_on_file_replacement`.
The local notify-subscriber/profile binding mechanism is retired, not simulated
as CP membership. Its replacement asserts actual CP owner/lineage selection,
deduplication, and exclusion of unrelated owners. Profile isolation remains
covered by `test_remote_outcome_current_core.py` and Aurora session input tests.

## Preserved / ported semantics

- Core reader lineage, missing sessions, surviving asks after deletion, unavailable
  decisions, and batched/per-chat stamps now use injected CP session rows/asks.
  The two missing-session refresh tests were consolidated. Board-coordinate
  invalidations and bounded JSON payload tests remain unchanged.
- Slim wire detail, dependency links, runs, missing-card behavior and bounded
  comments are covered by existing `test_current_aurora_card_detail.py`.
  Heartbeat publication stability is exercised by the CP selective-producer test;
  `_calm`/slim helpers retain their separate tests. Native heartbeat event cursors
  themselves no longer exist.
- `test_reader_batch.py` uses CountingCP and real core translation. Batch misses
  retry; the feed releases its reader on the owning thread. The old unbounded
  non-daemon failure loop is gone; the replacement always signals stop in finally.
- All five `test_pass_reads.py` tests remain, using CP transport. Cross-chunk
  sharing, deep copies, no negative memo, next-pass rereads, and mid-pass mutation
  are preserved. Next-tick invalidation is explicitly admitted as CP work rather
  than claimed to arise from removed local WAL cursors. Existing `test_cards_batch`
  covers raw singleflight, parent/run/membership mutation and executor shutdown.
- Seven retained-disposition scenarios exercise both the direct CP fallback and
  normal `CoreReaders.card()` translator through the existing HTTP fixture.
  Historical event tails do not establish a canonical `retained_stop` receipt;
  active spend-review evidence still reaches the reducer on both paths.
- The deleted-session case retains feed-level full-sweep/fast-refresh checks:
  no resurrected ask, no `needs_you`, no second revision and no stale source.
- Two selective-publication parameter cases use keyed CP hints and real readers;
  only the changed chat publishes and heartbeat-only changes do not publish.
- `test_board_lane_core.py` preserves refusal propagation and forbids local board
  discovery, without installing a fake deleted `conn` method.
- `benchmark_readers.py` now benchmarks injected CP transport plus real core
  translation/reduction, with explicit non-network/non-production limitations.

## Verification

- Targeted repaired tests plus CP regression suites: **82 passed in 18.88s**.
- Whole panel collection: **1096 tests collected in 4.66s**.
- Bounded whole-panel run reached >72% with no failures printed, then hit the
  deliberate 100s command ceiling; this is not a whole-suite pass claim.
- CP benchmark: 23 sessions / 23 bundles, 74 raw reads, no feed failures.
