# Fleet incidents are conditions, not product prerequisites

Required invariant: product lanes babybear/coglet/craftmax/chromax must never acquire hard dependencies on Hermes repair cards or fleet incident cards, including mislabeled same-product-lane incidents. Park on nonexpiring, nonchargeable system_condition waits and preserve independent human/budget holds.

- Establish canonical open repair ownership and reopen stale healthy condition epochs on every admission path, including reused legacy repairs and idempotent replays; checking only new-card creation loses outage custody.
- Normalize fault signatures across card admission, lease failure producers, Vetter matching, migration and completion. Test legacy title aliases as well as explicit metadata; disagreement can strand waiters on keys the repair never resolves.
- Install each independent condition wait before deleting its old edge. Resume partially migrated scheduled cards with residual infra edges after retryable registration/deletion errors, not only blocked cards.
- Require successful repair completion before resolving health; done with failed/partial/unverified is not recovery. Exercise both PATCH and actual lease completion, plus the scheduled reaper beyond the old retry deadline.
- Serialize canonical admission across Vetter and automatic failure producers. Preserve repair-row-before-condition ordering and refuse/retry rather than waiting through a legacy row/condition inversion.
- Verify deployed loaded code separately from source delivery. A missing native handoff capability on a running old Vetter is not repaired by file installation, idle counters or identity recovery; retain the qualified activation owner rather than bypassing custody.

Suggested mechanism: server admission guard plus deterministic Vetter conversion; use existing structural waits and canonical deployment controls. Any simpler mechanism satisfying the invariants is valid.
