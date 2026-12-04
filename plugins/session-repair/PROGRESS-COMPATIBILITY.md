# Progress producer compatibility: finite local source slice

This is PARTIAL, not a completed semantic progress conversion and not publication
approval. Integration/review/CI/publication belongs to t_f78bbcea3aab4f3c.
No shared scanner, legacy scanner, original mixed test, shared fixture, sibling
rule or core source is changed by this slice. The new module is not automatically
dispatched until the fixture/integration owner wires it.

## Exact hook

Load `progress_rules.py` as the progress rule module, after the real
`current_scan.py` has been installed as
`sys.modules['_session_repair_current_scan']`. Call:

    findings, refusal = progress_rules.diagnose(e, source, wanted, now, clock=clock)

`e` is the immutable exact-detail CanonicalCardEvidence acquired by the real
CanonicalSources. `source` must still have complete inventory and no acquisition
errors. `CAPABILITIES` has exactly BS-no-progress with coverage=partial and a
nonempty source/limitation reason. Findings retain the existing dictionary shape,
manual fix.commands=[], and runtime_progress='unknown'. No wake, nudge, reclaim,
hold-release, promotion or completion authority is added.

The module uses shared refusal/chronology/runtime_visibility helpers lazily, not
shared diagnose (which the integrator may itself dispatch here). That avoids both
an import cycle and recursive rule dispatch. It preserves exact run, nonempty
worker identity, current lease/heartbeat equality, fresh heartbeat, unexpired
lease, holds/budget/breaker/admission/dependency/decision/metadata/TTL guards.

The caller must retain the existing scan-wide fence: a first per-card diagnosis
is only a candidate. Any later inventory, detail, owner, elapsed, history or
freshness failure invalidates publication of all candidates. Calling this module
alone does not upgrade sequential CP GETs into an atomic snapshot.

`observe_card(e, now)` returns source-valued board report and exact-run liveness
facts with session_progress/process_progress/prediction explicitly unavailable.
Its events and comments remain separate ID namespaces; neither their lengths nor
progress credits are circuit_breaker.comment_count. This observation is NOT an
input to legacy evaluate/classify and is NOT a persistable prediction snapshot.

## Producer-by-producer disposition

Pinned core: 1e58fa714a3e636bf6188e84c94cccf7ef845865, Python 3.14.9.
Retained proof: attachment 76's nested cp-progress-proof.py plus actual quiet and
report GET JSON. That proof used the actual disposable CP PostgreSQL migrations,
card creation/lease claim/heartbeat/comment routes. This run replays those saved
responses through the real pinned core authenticated HTTP client and canonical
reader; it does not claim a new PostgreSQL producer execution. The older CP
checkout inspected in the prior run (11889ffd) lacks the newer actionability and
typed-wait projection; it must be refused, not default-filled into equivalence.

1. Board report visibility: supported narrow observation.
   Current CP exact GET has ordered card_events and a separate full ordered
   comments list. Ordinary heartbeat advances card.updated_at and card/run
   heartbeat without appending a card event. The four-hour ceiling anchors to
   source run start, all reports and any update unexplained by that heartbeat.
   It never calls board silence a stopped session. Own/system/unknown reports
   conservatively reset visibility; they are not labelled semantic progress.

2. Legacy task_events SQL / NOISE / last_progress_event: not a current semantic
   producer. Current namespaces differ (e.g. run.phase_changed,
   card.progress_credit); comments need not have card_events. Neither dropping
   unknown events nor mapping every non-NOISE event to semantic progress is
   justified. Current board event visibility is ported; semantic noise
   classification is unavailable. Nothing is restored through SQL forwarding.

3. Chat turns (_last_message_id): surviving current producer, NOT retired.
   gateway/session_stored_reads.py:497 transcript obtains a readable target,
   public persistence and resume_lineage_ids, then read_transcript with bounded
   paging/cursor binding. A CP owning_session_id alone provides neither the
   authorized gateway connection nor that readable target/cursor custody. The
   current source only verifies CP ownership, not a complete transcript read.
   Therefore absent transcript access is unavailable, not message id zero, an
   empty healthy chat, or an invented chat-turn timestamp. Numeric MAX(id) from
   an old physical session is not canonical lineage equivalence.

4. Legacy process_session_activity.annotate_background_activity and
   background_process_counts / _process_chats discovery: removed core module.
   hermes_cli/web_routers/profiles.py:418 annotate_background_activity returns
   rows unchanged. That no-op is NOT proof of no background work. The global
   cardless count/discovery path has no demonstrated current replacement and
   is retired as that specific path, not retirement of process production.
   This slice never invokes the no-op as an empty-authority substitute.

5. Per-session background processes (chat_processes): surviving producer,
   NOT retired. gateway/session_ancillary.py:226 read(kind='processes') requires
   an already-resident session, session:read authorization and current route;
   it does not cold adopt. _process_lineage at 652 obtains canonical compression
   lineage. process_snapshot at 685 uses only an already-imported registry,
   reads under its lock and matches BOTH routing key and owner in that lineage,
   agent or subagent set. It exposes process identity, command, running/exited,
   start/exit, completion reason and bounded output tail. Calling a public typed
   session read or global registry with CP profile membership is not equivalent
   custody. CanonicalSources has no authorized process.list capability, so
   process evidence remains unavailable, not {} or healthy_wait. It also exposes
   no log path/mtime; a bounded output tail is not monotonic log advancement.

6. predict / predict_process: unavailable on this source, NOT retired.
   There is no qualified process-log observation, producer receipt equivalent
   to external_watch state/detail, or complete session-turn evidence. Typed
   clock/card/producer waits belong to their separate rule owners; a deadline
   is not completion or successful wake authority. No timestamp, expected_s,
   queue position or future turn deadline is invented here.

7. evaluate / classify / snapshots: retained legacy algorithms, not newly wired
   current authority. Baseline, progress, valid_red, healthy_running,
   healthy_wait, clock_not_due, pending, missed_once/missed_twice/process_only
   require the original input equivalence before they can be asserted. Current
   observations deliberately cannot enter that path. Legacy snapshot v1 carries
   no current source/owner/lineage/cursor witness; a restart or old miss count
   cannot mint a prediction, rearm deadline or consecutive-miss finding. This
   module reads/writes no snapshot and preserves the narrow four-hour source
   ceiling without a baseline reset.

## Retained contracts and unresolved owned work

Original test_progress.py and mixed test_evidence_boundaries.py /
test_pending_obligations.py are unchanged, including terminal-parent custody,
current-run liveness, missing admission evidence, deliberate producer waits,
chat turn/own nudge exclusion, processes, miss spacing/reset and queue movement.
A passing new boundary test is not a conversion of those existing behaviors.
No mass skips or no-finding replacements are used.

Unresolved owned semantics: actual authorized session.transcript/process.list
acquisition plus custody-qualified snapshots/predictions/miss rearm. There is
no such capability in the settled CP-only CanonicalSources input contract.
Integration owner must settle a bounded authorized acquisition contract (or
explicitly accept those capabilities unavailable); this slice does not guess
one, introduce backend/private-holder imports, or re-open the accepted shared
Aurora local-owner limitation. Missing that contract is an internal escalation,
not a reason to mark the whole owned task green or publish a partial conversion.

## Verification

New test_current_semantic_progress.py exercises exact module API, inert/lazy
imports, unselected no-I/O, missing-helper and missing-source refusals, distinct
report IDs/counts, conservative report reset, exact-run positive findings and
custody/hold refusals, non-running unavailable evidence, source closure after a
positive observation, and legacy-snapshot non-consumption. It uses real
CanonicalSources and the real authenticated core HTTP client for wire tests,
not a fake helper or legacy SessionDB. Retained producer response replay proves
transport/parity only, not a new producer run or full semantic compatibility.

Full canonical core/no-core gate results, immutable head, failure IDs, hook
output and artifact hashes are recorded in the delivered evidence/manifest.
Any unowned failures remain failures, not skips or green compatibility claims.
