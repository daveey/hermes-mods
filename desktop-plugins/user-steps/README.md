# User Steps — TaskDrawer decisions

The existing session decision companion also contributes to the loaded TaskDrawer,
above diagnostics, when Desktop exports both `KANBAN_TASK_DETAILS_AREA` and
`useKanbanTaskDetails`. Older Desktop builds keep their existing session UI and do
not register a task contribution.

The drawer consumes `GET /api/plugins/user-steps/task-requests?board=B&task=T`
with the exact host-selected connection registry ID and profile. Missing owner
fields produce an inline unavailable message; no ambient connection/profile or
focused session is substituted. An empty response renders nothing, not a
synthetic Release action.

Every returned canonical v2 request must match the selected profile and its
`presentation.sourceRef` must identify the exact task, board and producer owner.
The original session, request ID and revision are retained. A second GET of that
exact request on the selected connection verifies the original producer/session
identity and revision; a producer gateway ID is never compared directly to a
Desktop registry connection ID, nor is another connection tried.

The standalone `DecisionRow` shows the complete scope, limits, exclusions,
outcomes and producer choices (including Release / Don’t release). It reuses the
same global operation lock, idempotency intent and authoritative operation
readback as the session UI, without requiring the owning chat to be focused.
There is no task-specific POST endpoint or generic task-unblock mutation.
The task reader also returns already-recorded exact bound requests after the
current offer closes. This is result discovery, not renewed consent: resolution
locks the choices, and the original operation/receipt endpoints determine pending,
failed, delivered or remaining-dependency results even after a hard reload. No
request scope or success assertion is persisted in browser storage.

Reads poll at the normal queue interval and refresh on decision-change events.
Scope switches immediately remove the previous task's rows and ignore late
responses. Exact read errors appear inline with a read-only **Reload actions**
button; same-scope last-known rows remain locked until a successful read.

## Tests

`test/task-decisions.test.mjs` mounts the wrapper with React/JSDOM and a mocked
backend. It covers registration, explicit routing, full scope, original
revision/session submission, shared locks, authoritative delivery readback,
unknown ownership, empty/malformed/foreign responses, read errors and retry,
timer polling, change events and late-response isolation on task switches.
The existing suites also exercise registration on SDKs without the optional seam.

Run with a Desktop checkout that has React and JSDOM dependencies installed:

```sh
HERMES_DESKTOP_DIR=/path/to/core/apps/desktop node --test desktop-plugins/user-steps/test/*.test.mjs
```

These are isolated mocked-backend tests, not proof of a live Desktop deployment
or a real Python-reader-to-mounted-drawer integration. No real approval or
restart is needed to run them.
