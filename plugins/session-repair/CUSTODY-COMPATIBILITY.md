# Finite custody compatibility slice (not an all-green repair release)

## Source and ownership

Recovered source: `61ee0ee069bb849d0c9621c3d89c5a2cae8de3b1` from
attachment75, SHA256 `ed64e3b41b5c02765b007631e4c7bfb7936c4440ca2a45cc01c65042969ef68b`.
Evidence76 SHA256 `a86e257100ed9bab378e6dee9875b2deac7b0a2a79e917faafe921ad584406e8`;
read `HANDOFF-qualified-history.txt` and existing `COMPATIBILITY.md`.
Public prerequisites `4cf70e410e37a8fa808397352568bdce2c457530` and
`ddd63c1b73c0d1d69616d9cee67d8039e1b61b99` remain ancestors.
Merged current main `ea8c271fd9ef99d2dd16af787cf0b39f752cf488` locally;
ask-gate conflicts and retired `tests/session_state_v2_support.py` resolved to
delete. Coach, ask-gate, lanes, orchestrator, risk-log and fast-rate-limit-fallback
remain deleted. Nothing is published or deployed.

Only this new module, its new test file and this document are authored here.
The integrator owns dispatch wiring, original-test integration, A3, review,
all-green canonical CI and publication. This module deliberately does not wire
itself into `current_scan.py`, modify `scan.py`, change shared fixtures, or
restore a removed helper. Do not interpret passing new tests as repairing the
original broad failures.

## Integration API

`unexplained_rules.diagnose(e, source, wanted, now, *, clock=None)` returns
`(list[existing finding dict], refusal_string_or_None)`. `CAPABILITIES` has exactly
one rule key, `BS-unexplained-wait`, with status, supported/unavailable/retired
variants and per-path reasons. Overall status is partial even if one orphan is
observed. Integrator must preserve partial coverage and visible diagnostics;
`None` refusal is not proof of complete rule coverage or mutation authority.

Call with immutable evidence acquired through qualified `CanonicalSources`,
inside its open complete scope, never a SQL/writable facade. The module performs
no source reads. Incomplete, errored or closed scopes refuse. Helpers `refusal`,
`chronology`, `unexplained_block` are loaded lazily from the existing
`_session_repair_current_scan` module identity; no reverse import or cycle.
Malformed chronology retains the shared `EvidenceUnavailable` exception so the
scanner's acquisition-publication fence is not lost. The optional clock rechecks
freshness after diagnosis, including clock rollback. Do not swallow a later
acquisition error and retain an earlier finding.

Dispatch only this selected rule here; preserve all other rule implementations.
Canonical finding shape/fingerprint and commands=[] are unchanged. A manual
finding never supplies a release, retry, wake, reclaim, spend or receipt permit.

## Finite producer mapping

The audited prior CP source is `aef6f070` (see evidence76's nested orphan evidence
`projection-proof.py`, `projection-proof-green.log`, `projected-cards.json`).
This slice replays those actual pure projection outputs through the pinned real
HTTP client; replay is not a new live CP execution. Current core pin is
`1e58fa714a3e636bf6188e84c94cccf7ef845865`, Python3.14.9.

1. Historical `rule_unexplained_wait:no_reason` tested blocked/raw NULL and
   `_park_reason(reason or error)`. Actual CP `state_projection._card_to_dict`
   projects raw NULL to human with unmet=0 (and red), dependency with unmet>0.
   GET does not retain the raw distinction. Projected human remains custody,
   even if no question/choices/typed hold is present. A blocked/NULL wire record
   is a corruption/refusal control, never a fabricated canonical positive.
   The historical no_reason variant is unavailable, not retired.
2. Current equivalent for orphan prerequisites is explicit canonical
   `block_kind=dependency`, `blocked_at`, `last_error`, complete empty dependency
   history and zero unmet count from GET `/v1/cards/{id}`. It produces only manual
   `orphan_dependency`, distinctly named, after 1800 seconds from the latest
   blocked_at/card update/event/comment/run start/end/heartbeat. Any reason,
   recorded dependency, active/unterminated run or card lease refuses or suppresses.
3. Historical `_human_request` called `kanban_human_request.needs_human`; malformed
   requests once yielded `invalid_human_request`. Current typed active holds
   (`state_projection.build_card_view`, created by structural-state/lease block
   producers) preserve human AND owning_session custody regardless of ask
   validity/age. Blocking question/choices and uninterpreted ask metadata refuse.
   The legacy ask validator is not a current missing-custody oracle. No ask is
   refiled or dismissed; that historical diagnosis is unavailable, not retired.
4. Historical `agent_owned_stalled` read `wait.agent_owned`, waiting_since and
   `_core_wait()` kinds, with a closeout_waking check. CP typed holds/waits,
   admission/run/lease and triage are real equivalents for custody observations,
   not permission to infer absent work from two hours of age. Those are ported
   as explicit refusals. Triage's ownership/old generic park age cannot produce
   an orphan observation. Historical agent-owned/triage diagnostics remain
   unavailable, not retired. The A3 closeout_waking producer seam is untouched.
5. All current evidence retains structural hold, budget/spend, circuit breaker,
   admission, unknown metadata, decisions, dependencies, scope and freshness
   refusals. They never expire merely because blocked_at is old. GET detail is
   sequential, not repeatable-read or an atomic server custody transaction.
6. Settled producerless `outcome_live_work`: no current outcome/live-work
   obligation producer. `Sources.outcome_rows` stays [], `chat_obligations` stays
   conservative True, quiet-chat findings stay []; no source access or authority.
7. Settled producerless `board_replica_reassessment`: no Board replica/rehome
   producer; `canonical_age_reassessment` stays False without source access.
8. Settled producerless `session_state_v2_obligation_rehome`: no v2 obligation/
   rehome authority producer; quiet-chat stays [] and reassessment False without
   I/O. Each of 6/7/8 has a separate current test. Their retirement does NOT
   retire current typed card waits, dependency guards, running/worker state,
   subscriptions or admission. No blanket retirement of active producers.
9. Generic same-episode atomic nudge has no current equivalent. `GET` then
   `POST unblock` is not a transaction or the former park/event/comment/hold
   witness. `nudge.fresh` and `wake_owner` refuse canonical observations before
   legacy I/O. The disposable live-mode nudge process is tested to produce only
   moved_on, no source/runner calls, no receipt/pending/sent records; local audit
   JSON is allowed. No legacy mutation or babybear-specific seam is substituted.
10. Shared Aurora bounded/local-owner discovery remains accepted unavailable.
    No fallback SQLite board, owner-membership heuristic, or re-ask is introduced.

## Verification and limits

`tests/test_current_custody_retirements.py` exercises this module directly via
existing authenticated loopback wire/real CanonicalSources, plus three separate
no-core no-I/O retirement tests. Existing fixture implementations are reused,
not replaced; inventory/detail are independent copies. All current findings have
commands=[]. The no-exec nudge test uses a disposable directory, real local JSON
I/O and refusal sentinels, not a substitute product wake implementation.

RED: tests fail with the module absent; retained raw log includes 3 failures,
3 passes, 35 setup errors. Initial GREEN attempts exposed only two incomplete
new fixture assumptions (comment author fields and inventory corruption handling),
then a missing disposable nudge audit directory; all logs are retained, not
misreported as implementation failures. Final focused and whole-suite results
are in the accompanying immutable evidence manifest. The whole canonical
core/no-core gates run on the committed tree with isolated HOME, dead CP aliases
and the unchanged reviewer-only network-default plugin. Other failures remain
visible and are not skipped, hidden, or relabeled repaired.

Explicitly outside this slice: `scan.notice_findings` legacy muted/kanban_notice/
notice-guarantee and `Sources.closeout_waking` producer integration (A3); richer
producer, progress, ready-worker and broken-chain work; original-test conversion;
whole-release approval/publication. No PR, push, live source/product access,
restart, deploy, source-hold release, or spending is authorized by this delivery.
