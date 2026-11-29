# Stuck chat with no scanner finding: reassess retained stops

The scanner excludes retained/scope/capability stops (triage with a pending decision). So a chat that "looks stuck" with zero findings is usually parked on one of those.

1. Find the cards. `session_tasks(<chat>)` can return nothing for a chat whose cards were created elsewhere. Take the card ids from the chat's latest Kanban notices (`cross_session read`), then `hermes kanban show <id> --json`.
2. Re-check the premise of the stop against live sources, not the card's last summary. A stop like "needs a GUI or privileged route on host X" often goes moot while the card is parked, because other paths satisfy the acceptance. Example: a later scheduled run goes green on a different host. For a red-main CI card, list every workflow on main (`gh run list --branch main --limit 100`, latest non-skipped run per workflow) and check the body's streak rule. That rule includes "no unfinished run since", so name any in-progress run as the thing still to wait for.
3. Premise moot: the card is still valid. Comment the run ids and the remaining wait, then run `hermes kanban release <id>`. That writes the goal-level mandate, renews the budget and promotes the card. Releasing beats archiving it and filing a replacement, because the replacement would lose the history and the acceptance.
4. Premise still holds: leave the retention alone. The stop's own notice names who releases it.
5. When downstream todo cards look stalled for days (coach `stalled_goal`), trace their `parents`. If they all wait on one live, running card, report that card as the single wall instead of taking them over.
