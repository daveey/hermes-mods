# Progress renderer ownership versus data coverage

Keep renderer ownership separate from model/data coverage: an exact connection/profile/session's mounted Panel owns legacy progress replacement during cold loading and unsupported/error states, even when `covers` is false. Never use that presentation predicate as decision authority; preserve `covers`, `showsDecision` and the decision companion's coverage semantics.

Repaint the Strip on hosting mount/unmount events and clean up subscriptions. Test mounted Panel+Strip loading, error, recovery, route/profile switching and unmount together, plus absent/older-plugin fallback; an explicit ownership false must not fall back to stale cached coverage.

A suppressed legacy strip does not prove model delivery or source freshness. Distinguish missing model bundles, heartbeat vouching and unrelated queue endpoint failures. A mutant that times out without a test verdict is not RED proof.
