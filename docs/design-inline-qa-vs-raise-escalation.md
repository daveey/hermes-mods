# Design: Inline Card/Digest Q&A (`Send`) vs. Explicit Escalation (`Raise`)

- **Status:** Design proposal (Item 12)
- **Target repos:** `daveey/hermes-mods` (`plugins/session-panel/aurora_asks.py`, `plugins/inbox/ask_contract.py`, `desktop-plugins/inbox/plugin.js`, `desktop-plugins/session-panel/`), `softmax-universe/daveey-hermes-control-plane` (additive ask/thread schema + `/v1/asks` filter)
- **Reference prior art:** `theory.git` commit `d53cebab` (*"Inline Story Q&A in Throw//Catch Build 83, Plus Live `/blueprints` and `/mods` Rooms"*, citing `eshear/throw-catch` `1cf732e` / Change Order #004)

---

## 1. Problem Statement

Today, Hermes Desktop's Attention Inbox (`GET /v1/asks`, normalized by `plugins/session-panel/aurora_asks.py` and gated for agent posts by `plugins/inbox/ask_contract.py`) is designed strictly for human-authority decisions (`clear_authority = 'human'`, `INTERACTIONS = {"approval", "credential", "publish_as_david", "physical", "preference"}`).

However, when an operator asks an exploratory or clarifying follow-up question on a Kanban card, session summary, or digest item, two failure modes occur:

1. **Inbox pollution:** Ordinary Q&A turns and agent follow-up replies spill into Attention Inbox (`incoming` / open asks) alongside genuine approvals, credentials, and operational exceptions, diluting signal-to-noise.
2. **Thread fragmentation:** When an exploratory question *does* turn into an operational exception that needs ongoing handling, multiple follow-up comments or worker updates can surface as separate asks or disconnected notifications instead of staying attached to a single Inbox item.

Throw//Catch Build 83 (`theory.git` `d53cebab`, Change Order #004) solved this cleanly by separating **`Send`** (ordinary inline Q&A kept beneath the story card and filtered out of Inbox `incoming`/`delivered`/`sent`) from **`Raise`** (explicit hold/secondary action that stamps `raised_exception = true` under the story's human-readable title and routes **one** consolidated case to the exception inbox, keeping all subsequent handling updates attached to that single item).

This document specifies the equivalent UX, data model, and API split for Hermes Desktop and Aurora Control Plane.

---

## 2. Design Goals & Invariants

1. **Structural routing only — never prose/regex inference.** Whether a Q&A thread appears in Attention Inbox is governed strictly by explicit structural fields (`thread_scope`, `raised_exception`), never by regex-matching message text or titles.
2. **Inline by default (`Send`).** Asking a question on a card, digest item, or session keeps the question and investigated answer inline under that item and completely out of Attention Inbox (`GET /v1/asks`, `list_open_asks()`, and `panel_requests_many()`).
3. **Single consolidated Inbox item on `Raise`.** Escalating a thread stamps `raised_exception = true` with a deterministic `consolidation_key`, creating at most **one** open Attention Inbox item per source object. All subsequent agent investigations, worker updates, and operator replies attach to that single Inbox item rather than spawning new rows.
4. **Preserve Attention Inbox human-authority boundary.** Agent-originated posts remain fail-closed behind `plugins/inbox/ask_contract.py` (`INTERACTIONS` allowlist + noise breaker). Human-initiated `Raise` escalations carry `actor = 'human:desktop'` and `raised_exception = true`, bypassing agent noise breakers while still enforcing single-thread consolidation.
5. **Backwards-compatible additive rollout.** Aurora CP schema and endpoint additions land independently and remain backwards-compatible with existing `aurora_asks.py` and Desktop clients.

---

## 3. UX Specification (`Send` vs. `Raise`)

### 3.1 Inline Composer on Cards & Digest Items

Every card drawer and digest item exposes a lightweight inline Q&A composer with two explicit submit modes:

| Control | Gesture / Shortcut | Behavior | Inbox Visibility |
| --- | --- | --- | --- |
| **`Send`** (primary) | Click `(↑)` or `Enter` | Posts an inline Q&A turn (`thread_scope = "inline_qa"`, `raised_exception = false`). Agent investigates and replies directly inside the card/digest thread. | **Hidden** from Attention Inbox (`incoming`, `delivered`, `sent`, badge counts). |
| **`Raise`** (escalation) | Long-press `(↑)` / split-button menu → **`Raise`** (or `Shift+Cmd+Enter`) | Stamps `raised_exception = true` under the card/digest's human-readable `display_title`, promotes/attaches the thread to **one** consolidated Attention Inbox ask, and dispatches operational handling. | **Visible** as a single consolidated item in Attention Inbox. |

### 3.2 Mid-Conversation Promotion ("Raise this thread")

If an operator starts with `Send` (expecting a quick explanation) and the agent's answer reveals an actual operational problem:

- Each inline Q&A thread header displays a secondary **`Raise`** action.
- Clicking **`Raise`** promotes the existing thread in place (`raised_exception: false -> true`) rather than creating a disconnected ask:
  - Prior inline Q&A turns are preserved as structured context (`peek_messages` / `context.qa_history`) on the newly raised Inbox item.
  - The inline card/digest thread switches to a linked badge (`Raised · Open in Inbox`) that deep-links to the consolidated Attention Inbox row.

### 3.3 Consolidated Lifecycle in Attention Inbox

Once a thread has `raised_exception = true`:

- **Display title:** Uses the card or digest item's human-readable title (`display_title`), never a raw synthetic ID (`card:<uuid>`) or truncated first line of a reply.
- **Follow-up updates stay attached:** Subsequent worker runs, Vetter diagnostics, or operator comments referencing the same `consolidation_key` append to the single Inbox item's timeline (`updates[]` / `peek_messages`), incrementing `update_count` and refreshing `updated_at` in place. No duplicate ask rows are created.
- **Resolution syncs back inline:** Resolving the Inbox item via `POST /v1/asks/{ask_id}/resolve` (or `submit_decide()` in `aurora_asks.py`) records the decision on the consolidated ask, closes the Inbox row, and renders the resolution summary inline on the originating card/digest thread.
- **Re-raising after resolution:** If a new exception is raised on the same card/digest after the previous consolidated ask was resolved, a new consolidated ask is opened (consolidation uniqueness is scoped to open asks: `WHERE state = 'open'`).

---

## 4. Data Model & API Contract

### 4.1 Structural Fields (Aurora CP)

Add explicit columns and a partial unique index on Aurora CP's `session_asks` table (note `session_asks_state_check` restricts `state` to `('open', 'answered', 'released', 'archived', 'withdrawn')`, and `build_open_attention_asks()` queries `WHERE a.state = 'open'`):

```sql
-- Additive columns on session_asks (Aurora CP migration)
ALTER TABLE session_asks
  ADD COLUMN IF NOT EXISTS thread_scope TEXT NOT NULL DEFAULT 'human_ask',
  ADD COLUMN IF NOT EXISTS raised_exception BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS consolidation_key TEXT,
  ADD COLUMN IF NOT EXISTS display_title TEXT,
  ADD COLUMN IF NOT EXISTS update_count INTEGER NOT NULL DEFAULT 0;

-- Enforce at most one open consolidated ask per source object
CREATE UNIQUE INDEX IF NOT EXISTS idx_session_asks_open_consolidation_key
  ON session_asks (consolidation_key)
  WHERE consolidation_key IS NOT NULL
    AND state = 'open';
```

Field semantics:

- `thread_scope`:
  - `'human_ask'` — existing native human-authority asks (`session_asks`, human-held cards, Vetter fail-safe). Unchanged behavior.
  - `'inline_qa'` — ordinary card/digest Q&A created via `Send`. Excluded from Attention Inbox.
  - `'raised_exception'` — Q&A thread escalated via `Raise` (`raised_exception = TRUE`). Included in Attention Inbox as a single consolidated item.
- `raised_exception`: explicit `BOOLEAN` (`FALSE` for `inline_qa`, `TRUE` when escalated via `Raise`). Any JSONB fallback check must test positive truthiness with `metadata->'raised_exception' = 'true'::jsonb` (or `IS NOT DISTINCT FROM 'true'::jsonb`), and exclude raised items with `metadata->'raised_exception' IS DISTINCT FROM 'true'::jsonb` (never `IS DISTINCT FROM 'false'::jsonb`, which evaluates to `TRUE` when the key is `NULL`/absent).
- `consolidation_key`: deterministic key per source object:
  - Card Q&A: `card:<card_id>`
  - Digest / story Q&A: `digest:<digest_id>`
  - Session Q&A: `session:<session_id>:<topic_hash>`
- `display_title`: human-readable title captured from the card/digest headline at raise time.

### 4.2 Aurora CP Endpoints

1. **Inline Q&A (`Send`):**
   - `POST /v1/cards/{card_id}/qa` (or `POST /v1/state/actions` with `action: "inline_qa"`):
     ```json
     {
       "source_kind": "card",
       "source_id": "card_123",
       "session_id": "local-abc",
       "body": "Why did worker-3 skip the merge queue?",
       "raised_exception": false,
       "actor": "human:desktop",
       "idempotency_key": "qa-uuid-1"
     }
     ```
   - Appends the Q&A turn to the card/digest inline thread without creating an open row in `GET /v1/asks`.

2. **Explicit Escalation (`Raise`):**
   - `POST /v1/state/actions` with `action: "raise"`:
     ```json
     {
       "action": "raise",
       "source_kind": "card",
       "source_id": "card_123",
       "session_id": "local-abc",
       "display_title": "Deploy aurora-cp migration 109 across hub",
       "body": "Worker-3 has been stuck on lease heartbeat for 20m — needs intervention.",
       "raised_exception": true,
       "consolidation_key": "card:card_123",
       "actor": "human:desktop",
       "idempotency_key": "raise-uuid-1"
     }
     ```
   - Atomically upserts on `consolidation_key` (for open `session_asks` rows):
     - If no open ask exists for `consolidation_key`: creates one `session_asks` row with `state = 'open'`, `thread_scope = 'raised_exception'`, `raised_exception = true`, `display_title`, and attaches any prior inline Q&A turns into `context.qa_history`. Raising an exception on an active, running, or completed card does **not** force a `card_holds` row onto the card unless the operator explicitly pauses/holds it.
     - If an open ask already exists for `consolidation_key`: appends the new message/update to that existing ask, increments `update_count`, updates `updated_at`, and returns the existing `ask_id` (`consolidated: true`).

3. **Attention Inbox Query (`GET /v1/asks` & `build_open_attention_asks()`):**
   - `state_projection.py` currently filters `session_asks` with `WHERE a.state = 'open'` and suppresses any `a.card_id IS NOT NULL` row unless its card matches `HUMAN_BLOCKED_CARD_PREDICATE_SQL` (a `blocked` card with a `clear_authority = 'human'` hold in `card_holds` or `block_kind IN ('human', 'needs_input')`).
   - Update `build_open_attention_asks()` with two explicit structural clauses:
     ```sql
     WHERE a.state = 'open'
       AND (a.thread_scope <> 'inline_qa' OR a.raised_exception IS TRUE)
       AND (
         a.card_id IS NULL
         OR a.raised_exception IS TRUE
         OR (<HUMAN_BLOCKED_CARD_PREDICATE_SQL>)
       )
     ```
   - This guarantees: (a) `inline_qa` rows never enter Attention Inbox, and (b) explicitly raised exceptions (`a.raised_exception IS TRUE`) remain visible in `GET /v1/asks` even when their originating card is `running`, `ready`, or `done` (not blocked on a `card_holds` row).
   - Optional query param `?include_inline_qa=true` (used only by card/digest detail drawers, never by Attention Inbox) returns inline Q&A threads for a specific `card_id` or `session_id`.

---

## 5. `hermes-mods` Integration Points

### 5.1 `plugins/session-panel/aurora_asks.py`

1. **`to_panel_request()` (lines 1104+):**
   - Project structural escalation fields onto the canonical panel request dict without prose heuristics:
     - `thread_scope`: `str(ask.get('thread_scope') or 'human_ask')`
     - `raised_exception`: `bool(ask.get('raised_exception') is True)`
     - `consolidation_key`: optional `str`
     - `update_count`: non-negative `int`
   - Prefer `display_title` over raw question first-line fallback when `raised_exception` is `True`.
2. **All open-ask & session-ask read paths (`_extract_asks_from_state()`, `list_open_asks()`, `panel_requests()`, `panel_requests_many()`):**
   - Defense-in-depth client filter via a shared helper `_is_inline_only_qa(ask)` (`thread_scope == 'inline_qa' and ask.get('raised_exception') is not True`): skip inline-only Q&A across `_extract_asks_from_state()` (line 412+), `list_open_asks()` (line 1530+), `panel_requests()` (line 1617+), and `panel_requests_many()` (line 1644+, including its fallback to `self.panel_requests()` when `len(raw_asks) >= 500` or `/v1/asks` returns `404`/`405`/`501`).
   - Deduplicate by `consolidation_key` (alongside `requestId` / `ask_id` inside `_append_unique_request()`, line 1522+) so consolidated threads never render twice in the Inbox list.
3. **New submission helpers:**
   - `submit_inline_qa(*, source_kind, source_id, session_id, body, idempotency_key=None, actor='human:desktop')`
   - `submit_raise(*, source_kind, source_id, session_id, display_title, body, consolidation_key=None, idempotency_key=None, actor='human:desktop')`
   - Both invalidate `_MISSING_SESSION_CACHE` via `invalidate_missing_session_cache(self.base_url)` on write, matching `decide()` and `resolve_ask()`.

### 5.2 `plugins/inbox/ask_contract.py`

- Keep `INTERACTIONS` (`approval`, `credential`, `publish_as_david`, `physical`, `preference`) fail-closed for all agent-owned families (`kanban`, `cron`, etc.).
- Do **not** relax agent admission rules: agents still cannot push ordinary Q&A or status chatter into Attention Inbox. Only explicit human `Raise` (`actor` in human desktop/TUI actors with `raised_exception = True`) or contract-valid human-authority asks enter Attention Inbox.

### 5.3 Desktop UI (`desktop-plugins/inbox/plugin.js` & `desktop-plugins/session-panel/`)

- **Card / Digest drawer:**
  - Add inline Q&A thread section with `Send` (default) and `Raise` (hold/split menu) buttons.
  - Display a subtle `Inline Q&A` pill while `raised_exception === false`, switching to an amber `Raised` pill + link to the Inbox item once `raised_exception === true`.
- **Attention Inbox (`desktop-plugins/inbox/plugin.js`):**
  - Render consolidated raised items with their `display_title`, a compact `Raised` badge, and an `update_count` pill when handling updates have attached.
  - Expanding the item shows the original inline Q&A context followed by chronological handling updates and standard resolve actions (`submit_decide()`).

---

## 6. Rollout & Verification Plan

1. **Phase 1 — Aurora CP (additive, land independently):**
   - Migration adding `thread_scope`, `raised_exception`, `consolidation_key`, `display_title`, `update_count` on `session_asks`, and the partial unique index `idx_session_asks_open_consolidation_key`.
   - `build_open_attention_asks()` (`GET /v1/asks`) filter excluding `thread_scope = 'inline_qa' AND raised_exception IS FALSE` and relaxing `HUMAN_BLOCKED_CARD_PREDICATE_SQL` when `a.raised_exception IS TRUE`.
   - `POST /v1/state/actions` support for `action: "inline_qa"` and `action: "raise"` with idempotent upsert on `consolidation_key`.
   - Unit + SQL query-plan tests (`test_cp_query_plans.py`).
2. **Phase 2 — `hermes-mods` adapter & Desktop UI:**
   - Update `plugins/session-panel/aurora_asks.py` (`to_panel_request`, `list_open_asks`, `panel_requests_many`, `submit_inline_qa`, `submit_raise`) + pytest unit tests.
   - Update `desktop-plugins/inbox/plugin.js` and `desktop-plugins/session-panel/` + browser tests (`select.browser.test.mjs`).
3. **Phase 3 — Live Verification:**
   - Verify on live Hermes Desktop via `~/.hermes/bin/hermes-desktop-probe`:
     - Sending an inline Q&A turn on a card renders the reply under the card while `GET /v1/asks` and Attention Inbox count remain unchanged.
     - Raising the thread creates exactly one Attention Inbox item under the card's human-readable title; posting two follow-up updates increments `update_count` on that single item without adding new Inbox rows.
     - Resolving the Inbox item clears Attention Inbox and reflects the decision back in the card's inline thread.
