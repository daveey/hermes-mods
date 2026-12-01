# spin-out

Finds the follow-up work left at the end of a Hermes Desktop session and offers it in a panel above the
composer. For each follow-up you can:

- **click it** to launch it as a new session with a self-contained brief and an `@session` link back,
- **All (n)** to launch every remaining one,
- **Kanban (n)** to put the remaining ones on the active Kanban board, one card each. Cards are assigned to the
  session's profile, linked to the parent session, and work in its directory. A second click returns the same cards
  (idempotency key), so there are no duplicates.

## The parent is told what was spun out

Every launched child and every created card is recorded per parent session in `<hermes_home>/spin-out/spun.json`
(`POST /spun` from the desktop for sessions; `/kanban` records cards itself). On the parent's next turn the agent hook
(`__init__.py`, `pre_llm_call`) adds a one-time note: these follow-ups are owned elsewhere (`@session:<profile>/<id>`
or `Kanban card <id> on board <b>`), so don't offer or redo them. Later plans for that session (and its compressed
continuations) skip them too. Each child's brief already ends with an `@session` pointer back to the parent.

## A child takes over the parent's cards

A brief often hands over a card ("Drive kanban card t_… to completion"). On the child's first turn the agent hook
links every card that the brief names, that the parent chat is linked to (an unreleased `task_chat_links` row or a
`tui` subscription), and that is still open to the child chat. It uses core's `adopt_next_step`: `hermes kanban
notify-subscribe … --platform tui` for a card on this gateway, `hermes-hub adopt-task` for another gateway's card.
The child gets a `[spin-out]` note listing what it now owns. If a link fails, the note gives the exact command to
run. Without this, the child's task list stayed empty while it waited on the card (kanban-abb8d6e8a7).

## When it appears

- **Automatically, when a turn finishes** in the focused session and its last reply mentions follow-up work
  ("next steps", "still open", "not done yet", "want me to…"). A regex cue filter runs first, so most turns cost
  no model call. An unchanged reply reuses the cached plan, and a dismissed panel doesn't come back for the same reply.
  Palette: *Spin out: toggle automatic follow-up panel*.
  The automatic panel goes through the [coach](../coach/) gate (`window.__coach.claim/report`): it waits while another
  coaching panel is up, and a dismissal mutes it for the session.
- **On demand** with ⇧⌘F (always plans). On first load the built-in session search moves to ⌥⌘F.

## How it works

- `desktop-plugins/spin-out/plugin.js` watches `busyBySession` for the focused runtime flipping busy → idle,
  then calls `POST /api/plugins/spin-out/plan {auto: true}`. It also renders the banner.
- `core.py`: reads the transcript (read-only `state.db`) and asks the aux model (task `spin_out`) to split the
  follow-ups into independent, self-contained child prompts. Every follow-up becomes a launchable task, including
  ones that need you (a decision, credentials, a physical action): that child does the agent-side work, asks you for
  the one thing it needs, and verifies afterwards. Nothing is "left for you" outside the list. `kanban_cards()` creates the cards through
  `hermes_cli.kanban_db.create_task`.
- `GET /ping` reports `api: 3` (2 = auto + `/kanban`, 3 = `/spun`). Against an older backend (the plugin updated, but the backend not restarted yet), the
  desktop half skips the auto check and hides the Kanban button. Restart the backend (or the app) after updating.

## Aurora-primary behavior

For the default session store and Kanban home, Aurora-primary mode reads sessions/messages and creates
cards through the Aurora clients without opening SQLite. Explicit alternate stores retain their legacy
paths. Missing optional clients and service failures return bounded errors (per card for creation);
only a successful absent-session lookup is reported as `unknown session`.

Aurora card linking does not mutate `metadata.linked_sessions` as a substitute for supported adoption.
It requires an explicitly supplied `next_step` adapter that returns a complete supported adoption command.
Without one (including when only a runner is supplied), it reports `ok: false` and asks for supported card
adoption and child-chat task-list confirmation. The legacy `adopt_next_step` resolver reads local SQLite
and is deliberately not called in Aurora mode. A successful command exit is reported as command success,
not independent proof of task-list visibility. Lookup failures are reported rather than silently skipped.

## Tests

```bash
cd plugins/spin-out
uv run --with pytest --with fastapi --with httpx python -m pytest -q -p no:cacheprovider tests
PATH=$(ls -d ~/.nvm/versions/node/v2*/bin | tail -1):$PATH bash tests/desktop/run.sh   # desktop flow, mocked SDK
```
