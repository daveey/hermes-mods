# session-rotate

Pre-compaction context rotator for Hermes interactive chats (`plugins/session-rotate/` + `desktop-plugins/session-rotate/`), paired with [spin-out](../spin-out/).

## Why

In-place context compaction (`ContextCompressor`) splices a summary marked `REFERENCE ONLY`, which can cause long coding or operations sessions to lose active thread state or pay increasing prompt-token overhead near the threshold. `session-rotate` complements `compression.prepare_ahead` by giving interactive sessions a zero-stall escape hatch **before** compaction fires:

1. **Background active handoff pre-staging (`post_api_request` + `post_llm_call`):**
   - Tracks exact API prompt token usage in memory with zero per-request disk I/O.
   - Once an interactive session (`desktop`, `local`, `tui`, `cli`, `gui`, `acp`) reaches **75%** of its configured compaction threshold (`compression.threshold`, `compression.model_thresholds`, or `compression.threshold_tokens`), spawns a bounded daemon thread (`contextvars.copy_context()`) off the turn's critical path.
   - Synthesizes an **active** 5-section continuation brief (`Active Goal`, `Decisions & Constraints`, `Workspace, Branches & Open Cards`, `Completed & Dead Ends`, `Immediate Next Step`) via subscription-backed `hermes-pool-llm ask --tier fast --system ...` when installed, falling back to `auxiliary_client` (`task="session_rotate"`) and a deterministic zero-LLM extractor.
   - Untrusted context and transcript text are fenced inside `<session_context>...</session_context>` and `<session_transcript>...</session_transcript>` with closing-tag escaping. Re-staging is gated by both visible message delta (`>= 6` new messages) and elapsed time (`>= 90s`).
   - Atomically writes `<HERMES_HOME>/session-rotate/handoffs/<session_id>.{json,md}` (`0700` dir, `0600` files).

2. **1-click Desktop composer banner + unattended opt-in (`desktop-plugins/session-rotate/plugin.js`):**
   - Polls `GET /api/plugins/session-rotate/v1/status` after a finished turn or session switch (zero LLM calls).
   - Above 75% of threshold, renders a compact composer pill (`↻ Rotate session · 82% of compaction · handoff ready`) sharing `coach`'s nudge bus when present. If in-place compaction drops live tokens below threshold first, the banner clears immediately.
   - Clicking **Rotate** fetches the pre-staged brief (`POST /v1/handoff`), creates `<Title> (Cont.)` in the same `cwd` and profile on the active gateway, submits the active handoff brief + `@session:<profile>/<parent_id>` pointer, records the rotation (`POST /v1/rotated`), archives the bloated parent session (`session.archive`), and focuses the continuation chat.
   - **Keep parent** rotates without archiving the parent. Command palette actions (and `⌥⌘R`) allow rotating on demand at any context size, toggling the automatic banner, or opting into unattended auto-rotation at `>= 88%` of compaction threshold.

3. **Kanban card handover (`pre_llm_call`):**
   - On the rotated continuation's first turn, automatically hands over open Kanban cards from the parent session: in Aurora-primary mode, cards directly owned by the parent chat rebind `owning_session_id` to the continuation chat (while shared/inbox cards preserve their owner and link via `metadata.linked_sessions`); in SQLite mode, links via `adopt_next_step`.

## Tests

```bash
scripts/test-all --no-core --exact -k plugins/session-rotate
node --test desktop-plugins/session-rotate/test/plugin.test.mjs
```
