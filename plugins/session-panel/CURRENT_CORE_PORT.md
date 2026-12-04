# Current-core panel source boundary

Qualified source base: mods `764de577172950c50feaa8ea33fc462d0eec47cb`;
core `1af8659952979b32d4c08f8ed0e16fb24c9c1228`.
This slice does not restore the services removed by mods main #860. It is not
aggregate integration, final CI, native-Mac qualification or deployment evidence.

## Surviving reads

- Local session existence uses an owned `open_persistence_reader(home)` and
  `lineage.current_segments` in chunks of 400, then `sessions.owns_session`.
  Decisions do not hydrate prompts or read the retired local outcome column.
  Parent stamps/walks use the current typed SessionRecord parent field; walks
  stop at cycles or 50 IDs. No raw SessionDB or generic SQL facade is installed.
- The live remote `aurora_sessions.get_sessions_batch` producer remains scoped
  by profile and exact requested IDs. Its existing core fallback owns old-server
  protocol compatibility. The panel cache is bounded to 512 entries/three seconds,
  keyed by profile, endpoint and a credential digest (same public configuration
  precedence as the core transport). Values are copied. Missing sessions suppress
  asks, malformed non-null outcomes are per-chat failures, refusals never select
  a local SQLite authority. `get_session_outcome` remains a supported core read.
- Local board display rows are current `Task.from_row` projections with creator
  precedence and profile-scoped TUI subscriptions. Per-pass membership/card values
  are copied; native connections are query-only and thread-owned. Event tails use
  the canonical bounded raw reader, not a removed packed-row optimization.
- The removed semantic revision producer is replaced by conservative native file
  invalidation. The fixed 48-byte WAL-index header supplements stat hints, so a
  COMMIT cannot hide behind pre-commit frame-file mtime/size. It is a wake hint,
  not a snapshot certificate. Heartbeat-only hydration does not change publication.
- Current Aurora card translation owns wait/attention presentation. Detached
  legacy actionability payload validation remains display-only. Local unverified
  rows cannot manufacture asks or terminal success.

## Explicit retirements and replacement controls

Current core has no `kanban_session_activity`, `kanban_db_sync`,
`kanban_task_change`, `kanban_actionability_sources`, `kanban_session_wait_rows`,
`kanban_triage_attention`, `kanban_wake_check`, `kanban_retain`,
`kanban_continuation`, `hermes_state_outcome` or `hermes_state_page_pack` producer.
Its `kanban_db.schedule_task` accepts reason/expected_run_id, not awaiting,
clock_only, wake_check or continuation authority. Historical retained events do
not mint a current retained-stop receipt. No fake replacement schema, shim,
import allowlist or new skip provides those missing authorities.

The removed tests below required those producers or their replica/certificate
contracts. Replacements are behavior tests, not a waiver of surviving assertions:

- `test_current_core_compat`: actual producer absence, local display without
  actionability/wake/retained authority, no retired shadow inventory/card read.
- `test_board_lane_core`: primary CP refusal cannot read a native fallback board.
- `test_wait_hydration` + `test_waiting_blocker`: actual current Aurora translator
  for clock/CI/deploy/card waits; exact reason and actor carriage; recovery and
  owner/profile/board isolation. Snapshot injection is explicitly a fixture.
  Shell-SQL watch inference is retired: current core treats the shell check as
  opaque, not authority to infer four watched cards.
- `test_actionability`: detached legacy payload identity/malformed/terminal/human
  invariance controls, not a claim that a current local producer emitted it.
- `test_retained_disposition`: historical events cannot override current spend
  review or mint disposition. The detached fixture labels its receipt explicitly.
- `test_core_readers`, `test_reader_batch`, `test_board_membership_batch`,
  `test_pass_reads`, `test_pass_stamps`, `test_scoped_session_reads`: actual typed
  stores, creator/subscriber precedence, per-pass reuse/copy and connection
  lifetime, deletion, cycle termination and no unrequested scalar decision reads.
- `test_wal_commit_hint`, `test_selective_producer`, `test_event_recovery`:
  native commit visibility and unchanged publication/event acceptance, without
  recreating a retired reconciliation producer.
- `test_event_transport` + `test_done_run_stats`: raw-row oracle, newest bounded
  tail, codec values, ordering, fresh reads and replacement; packed-cell handoff
  performance assertions are retired with the absent optimization.
- `test_external_capture`: no legacy origin/replica read even if a stale adapter
  remains importable. Current remote outcome cache fences/copy/failure coverage
  lives in `test_remote_outcome_current_core` and `test_remote_outcome_feed`.

`tests/probe_current_cp.py` separately starts a disposable PostgreSQL 17 and real
CP app with reaper/model execution disabled. It proves authenticated card-lifecycle
producer -> outcome route -> public current core client -> panel reads, profile
and missing-session isolation, credential-switch refusal and no SQLite fallback.
It is not an automatically skipped canonical-suite test. Run explicitly with the
CP dev Python, `--cp`, `--core`, and a new absolute `--workspace` path.

## Source-level inventory of retired/replaced test functions

This list is derived from the qualified base and final source AST. It is not a
pytest case count; parameter expansion is preserved in the attached full logs.

- `test_actionability.py::test_blocker_trigger_absolute_deadline_and_receipt`
- `test_actionability.py::test_demand_bound_one_describe_no_report_no_writes`
- `test_actionability.py::test_diagnostic_bootstrap_first_mutation_and_convergence`
- `test_actionability.py::test_diagnostic_signature_and_projection_share_snapshot`
- `test_actionability.py::test_heartbeat_key_deadline_and_wire_revision_stable`
- `test_actionability.py::test_local_reader_uses_real_v1_and_reducer_owner_action`
- `test_actionability.py::test_missing_deadline_is_never_invented`
- `test_actionability.py::test_optional_adapter_failure_never_breaks_hydration`
- `test_actionability.py::test_projection_uses_existing_pinned_sql_snapshot`
- `test_actionability.py::test_schedule_is_time_neutral_including_action_instruction_and_snapshot`
- `test_actionability.py::test_source_mutations_refresh_demanded_inputs`
- `test_actionability.py::test_source_named_administrative_owner_inputs`
- `test_aurora_inputs_and_reply.py::test_aurora_outcomes_only_read_requested_ids_and_reuse_short_cache`
- `test_aurora_inputs_and_reply.py::test_aurora_primary_lineage_core_lineages_and_runtime_inputs`
- `test_aurora_inputs_and_reply.py::test_inputs_read_batches_subagent_titles_and_isolates_fallback_errors`
- `test_aurora_inputs_and_reply.py::test_inputs_read_uses_aurora_session_outcomes_when_state_db_conn_is_none`
- `test_board_lane_core.py::test_remote_parent_status_and_removal_admit_child_without_hydrated_parent`
- `test_board_membership_batch.py::test_lineage_members_equal_the_per_lineage_selector_in_order_and_via`
- `test_board_membership_batch.py::test_lineage_members_hold_for_every_chat_ordering_against_a_reversed_pass_list`
- `test_board_membership_batch.py::test_pass_reads_membership_once_per_status_set_with_unchanged_answers`
- `test_board_template.py::test_synced_template_keeps_fresh_capture_custody_and_commit_visibility`
- `test_board_template.py::test_template_real_connect_matches_fresh_schema_and_mode`
- `test_core_readers.py::test_card_keeps_queue_changes_and_recorded_evidence`
- `test_core_readers.py::test_card_omits_queue_scoring_by_default`
- `test_core_readers.py::test_cheap_decision_inputs_match_outcome_normalization_without_board_reads`
- `test_core_readers.py::test_semantic_capture_owns_and_closes_one_query_only_connection`
- `test_core_readers.py::test_semantic_cursor_coverage_loss_is_full`
- `test_core_readers.py::test_semantic_cursor_does_not_adopt_failed_capture`
- `test_core_readers.py::test_semantic_cursor_includes_new_remote_chat_links`
- `test_core_readers.py::test_semantic_cursor_regressed_revision_invalidates_all`
- `test_direct_aurora_asks.py::test_aurora_kanban_missing_is_primary_never_raises_attribute_error`
- `test_done_run_stats.py::test_event_transport_bounds_handoffs_and_keeps_newest_receipt`
- `test_done_run_stats.py::test_transport_cell_bound_and_storage_types`
- `test_done_run_stats.py::test_transport_fallback_for_old_core_and_missing_json`
- `test_event_transport.py::test_event_tail_one_handoff`
- `test_event_transport.py::test_helper_failure_is_not_rescued`
- `test_external_capture.py::test_external_capture_held_reference_is_owner_qualified`
- `test_external_capture.py::test_external_capture_partitions_canonical_rows_and_preserves_evidence`
- `test_inputs.py::test_absent_activity_modules_do_not_record_input_errors_but_runtime_errors_do`
- `test_inputs.py::test_presentation_reads_canonical_requests_without_reconciling`
- `test_inputs.py::test_process_inputs_and_read_forward_started_at`
- `test_inputs.py::test_reads_current_lifecycle_without_writes_and_reuses_runtime_producers`
- `test_inputs.py::test_unenrolled_gateway_does_not_abort_local_inputs`
- `test_links_inventory_memo.py::test_inventory_does_not_borrow_a_racing_replacement_expiry`
- `test_links_inventory_memo.py::test_inventory_does_not_certify_a_racing_write`
- `test_links_inventory_memo.py::test_inventory_reuses_only_matching_cursor_alias_and_scope`
- `test_links_inventory_memo.py::test_old_core_without_certificate_keeps_strict_reads`
- `test_listed_statuses_fallback.py::test_core_readers_linked_and_done_fallback_include_running_todo_triage`
- `test_needs_you_contract.py::test_lane_and_panel_card_attention_sets_match`
- `test_reader_batch.py::test_batch_failure_falls_back_to_stable_lineage_reads`
- `test_reader_batch.py::test_batch_reuses_real_local_replica_and_queue_reads_without_losing_associations`
- `test_reader_batch.py::test_busy_fallback_bundle_is_retried_and_only_vouched_after_recovery`
- `test_reader_batch.py::test_graph_population_uses_bounded_commits_with_real_membership`
- `test_reader_batch.py::test_origin_alias_obligation_survives_union_replica_selection`
- `test_reader_batch.py::test_primary_mirror_pass_shares_one_read_with_the_per_lineage_answer`
- `test_reader_batch.py::test_primary_mirror_union_falls_back_when_its_evidence_read_failed`
- `test_reader_batch.py::test_primary_mirror_union_keeps_attested_and_parked_cards_as_each_chat_reads_them`
- `test_reader_batch.py::test_primary_mirror_union_whose_attestation_failed_is_found_out_by_the_real_recheck`
- `test_reader_batch.py::test_shared_reads_keep_per_lineage_busy_memos_current`
- `test_reader_batch.py::test_union_execution_error_does_not_spread_to_other_lineages`
- `test_reader_batch.py::test_unreadable_ledger_does_not_make_absent_lineage_successful`
- `test_retained_disposition.py::test_retained_stop_outranks_later_spend_review`
- `test_retained_disposition.py::test_stale_retained_stop_keeps_disposition_separate_from_current_trust`
- `test_selective_producer.py::test_core_readers_board_write_reconciles_only_the_chat_whose_card_it_touched`
- `test_triage_ownership.py::test_explicit_triage_timestamp_without_events_is_supported`
- `test_wait_hydration.py::test_hydrated_wait_accepts_serving_gateway_alias`
- `test_wait_hydration.py::test_hydrated_wait_rejects_conflicting_owner`
- `test_wait_hydration.py::test_named_producer_parks_keep_their_line_and_carry_the_reason`
- `test_wait_hydration.py::test_real_hydration_preserves_intermediate_producer`
- `test_wait_hydration.py::test_real_retained_agent_transition_names_decision_owner`
- `test_wait_hydration.py::test_recovery_clears_the_reason_through_the_real_reader`
- `test_wait_hydration.py::test_same_card_id_on_two_owners_keeps_each_owners_reason`
- `test_wait_hydration.py::test_screenshot_row_clock_park_behind_an_open_parent`
- `test_wait_hydration.py::test_screenshot_row_event_watch_with_clock_backstop`
