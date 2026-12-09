# Value Scoring v2: Waste Attribution, Objective Outcomes & Optimization Progress

- **Status:** Active
- **Date:** 2026-12-09
- **Repos:** `softmax-universe/daveey-hermes-control-plane` (Slice 1), `daveey/hermes-mods` (Slices 2–5)

## 1. Problem Statement & Baseline Evidence

Value Scoring v1 produces a clean fleet-level scalar (`val/min`, `val/Mtok`, `meta %`), but fails on the two questions an operator actually needs answered while optimizing the factory:
1. **Where are we being wasteful right now?**
2. **Are our optimizations producing real progress rather than metric drift?**

Baseline 7-day telemetry from `hermes-hub` (`throughput_value`, 2026-12-09):
- **915** settled events (`+3,789` gross) vs **362** failure penalties (`-607`) and **135** regression clawbacks (`-689`) = **`+2,493` net** (`+0.98 val/Mtok`).
- **963** positive product cards (`1:81, 2:106, 3:121, 4:145, 5:138, 6:254, 7:112, 8:6, 9–10:0`) vs **1,282** deterministic `0`-value overhead cards and **284** LLM-judged `0`-value cards.
- **`0` human calibration anchors** in `calibration_examples`.

Five structural gaps limit v1:
1. **No per-card or per-lane token attribution:** `val/Mtok` divides fleet value by fleet `tokens_io`, blurring a `+3.0/Mtok` lane and a 40M-token wedged loop into one average.
2. **Card-slicing inflation:** Scoring isolated cards `0–10` lets 5 small slices of one feature outscore 1 cohesive PR (`5 × 4 = 20` vs `1 × 7 = 7`).
3. **Prose-only settlement & noisy `is_self_regression`:** `delivery_factor` and `is_self_regression` (`138` cards / `-689` val, exceeding all `362` run failures combined) are inferred from summary prose rather than objective merge/revert facts.
4. **2-way `product / meta` misclassifies real Hermes platform engineering as overhead:** `lane="hermes"` lumps merged control-plane / `aurora-wake` / `hermes-mods` fixes into the same bucket as `scout`/`critic`/`retro` ceremony and noisy alerts (pushing the live chip to `meta 76%`).
5. **Unanchored judge scale:** With `calibration_examples = 0`, `claude-haiku-5-5` compresses scores around `6` with no ground truth from operator ratings.

---

## 2. Design Goals & Non-Goals

### Goals
- Surface two un-gameable objective metrics alongside `val/Mtok`:
  - **`waste_token_share_pct`:** share of tokens spent on failed/timed-out/interrupted/cancelled runs, retries beyond the winning run, archived/unmerged cards, and non-blocking ceremony.
  - **`merged_prs_per_mtok`:** merged non-reverted PRs per 1M input+output tokens.
- Attribute `tokens_used`, `waste_tokens`, `val_per_mtok`, and `merged_prs` **per lane** and **per card**, surfacing a **Top Token Sinks (24h)** view for immediate waste triage.
- Upgrade card classification from 2-way (`product` / `meta`) to **3-way (`product` / `platform` / `ceremony`)** so merged Hermes infra PRs are tracked separately from ceremony overhead.
- Ground `delivery_factor` and regression clawbacks in **objective Aurora CP / GitHub outcomes** (`merged_pr`, `merged_sha`, `completion_outcome`, `reverted`, `fixup_of_pr`), reserving the LLM judge for impact sizing.
- Make seeding 10–15 `calibration_examples` a 60-second guided flow inside the Throughput HUD.

### Non-Goals
- Changing `VALUE_SOURCE_CUSTODY.md` custody semantics or touching legacy SQLite fallback paths.
- Breaking existing `/v1/cards/throughput`, `/api/plugins/throughput/v1/series`, or `/api/plugins/throughput/v1/value` consumers (all additions must be strictly backwards-compatible / additive).
- Introducing hardcoded model pins for scoring or workers.

---

## 3. Target Architecture & Contracts

### 3.1 Aurora Control Plane: `GET /v1/cards/efficiency-ledger` (Slice 1)
Additive read-only endpoint in `hermes_control_plane/routes/_cards_queries.py`:
- **Query params:** `since_seconds: int = 86400` (`60..30*86400`), `limit_sinks: int = 25` (`1..100`).
- **Data source:** `card_runs` (`input_tokens`, `output_tokens`, `cost_usd`, `status`, `outcome`, `started_at`, `ended_at`) joined to `cards` (`id`, `title`, `lane`, `status`, `completed_at`, `metadata`), using a **single JSONB detoast per row** via `LEFT JOIN LATERAL jsonb_to_record(CASE WHEN jsonb_typeof(c.metadata) = 'object' THEN c.metadata ELSE '{}'::jsonb END) AS m(...)` and offloading JSON/ETag serialization via `asyncio.to_thread` when row count `>= 200`.
- **SQL hygiene:** Pair any new partial/composite index on `card_runs(started_at DESC)` with an `EXPLAIN (COSTS OFF)` test in `tests/test_cp_query_plans.py`.
- **Response shape:**
  ```json
  {
    "since_seconds": 86400,
    "totals": {
      "input_tokens": 0,
      "output_tokens": 0,
      "total_tokens": 0,
      "waste_tokens": 0,
      "waste_token_share_pct": 0.0,
      "merged_pr_count": 0,
      "reverted_pr_count": 0,
      "merged_prs_per_mtok": 0.0
    },
    "by_lane": [
      {
        "lane": "craftmax",
        "total_tokens": 0,
        "waste_tokens": 0,
        "waste_token_share_pct": 0.0,
        "merged_pr_count": 0,
        "reverted_pr_count": 0,
        "done_cards": 0,
        "failed_runs": 0
      }
    ],
    "top_sinks": [
      {
        "card_id": "t_...",
        "title": "...",
        "lane": "craftmax",
        "status": "done",
        "role": "",
        "non_blocking": false,
        "total_tokens": 0,
        "waste_tokens": 0,
        "run_count": 3,
        "failed_runs": 2,
        "merged_pr": true,
        "merged_sha": "abc123...",
        "reverted": false,
        "completed_at": 1796800000.0
      }
    ],
    "cards_by_id": {
      "t_...": {
        "total_tokens": 0,
        "waste_tokens": 0,
        "run_count": 1,
        "failed_runs": 0,
        "merged_pr": true,
        "merged_sha": "abc123...",
        "reverted": false,
        "fixup_of_pr": null
      }
    }
  }
  ```
- **Waste token definition (`waste_tokens`):** Sum of `input_tokens + output_tokens` on runs where:
  1. `card_runs.status IN ('failed', 'timed_out', 'interrupted', 'cancelled')`, OR
  2. The run is an earlier retry on a card that later succeeded (all runs except the final successful run), OR
  3. The card reached `archived`/`cancelled` with `merged_pr = false`, OR
  4. The card is non-blocking (`metadata->'non_blocking' = 'true'::jsonb`) or carries an overhead meta-role (`scout`, `critic`, `promoter`, `retro`, `judge`, `shepherd`, `accelerate`, `vetter`).

### 3.2 3-Way Work Taxonomy (`product` / `platform` / `ceremony`) (Slice 2)
In `plugins/throughput/overhead.py`:
- Introduce `classify_card_category(title, body, *, lane, tags, role, non_blocking) -> tuple[str, str]` returning `("product" | "platform" | "ceremony", reason)`:
  - **`ceremony`** (`0` value, true overhead): `non_blocking=True`, `role in OVERHEAD_META_ROLES`, ceremony tags/prefixes, `OVERHEAD_TITLE_PATTERNS` / `OVERHEAD_BODY_PATTERNS`, or pure-ops noise lanes (`meta`, `alerts`, `alarms`, `canary`, `probes`, `triage`, `housekeeping`, `self-work`, `self_work`, `self-heal`, `selfheal`, `monitor`, `monitoring`).
  - **`platform`**: cards in `PLATFORM_LANES = frozenset({"hermes", "ops", "infra", "maintenance", "system"})` that do **not** match any `ceremony` rule.
  - **`product`**: all remaining cards (`babybear`, `craftmax`, `coglet`, `chromax`, `askeve`, `research`, `games`, etc.).
- Keep `classify_overhead_card(...)` / `is_overhead_card(...)` returning `True` for `ceremony` (and document/preserve any explicit compatibility expectations in tests).
- Expose `product_cards`, `platform_cards`, `ceremony_cards`, `ceremony_ratio_pct` alongside legacy `overhead_cards` / `overhead_ratio_pct` in `series.py` (`product_summary`) and `value_series.py` (`chip_summary`).

### 3.3 Objective Settlement, Objective Regressions & Anti-Slicing (Slice 3)
In `plugins/throughput/value_scorer.py`, `value_store.py`, and `value_series.py`:
- **Objective `delivery_factor` rules:**
  - `archived`/`cancelled` without verified `merged_pr` → `delivery_factor = 0.0`.
  - `completion_outcome == "failed"` → `delivery_factor = 0.0`.
  - Code card with verified `merged_pr` (or non-code/research card with `completion_outcome == "passed"`) → `delivery_factor = 1.0`.
  - Unmerged open/draft PR on a `done` card → capped at `<= 0.25`.
- **Objective regression clawbacks:**
  - Trigger automatic `regression_clawback` only on objective evidence: `reverted == True`, `fixup_of_pr` referencing a PR merged `<48h` ago, or `main-red` incident linkage.
  - Keep LLM `is_self_regression` as an advisory rationale tag (no automatic clawback without objective evidence), eliminating false penalties on normal follow-up bug fixes.
- **Anti-card-slicing prompt context:**
  - Pass `merged_pr_count`, `linked_sibling_count`, and `total_tokens` into `SETTLE_SYSTEM_PROMPT` so small incremental slices are scored proportionally to real shipped scope.
- **Efficiency ledger integration:**
  - Fetch `/v1/cards/efficiency-ledger` (cached 60s, graceful degradation when CP lacks the endpoint) and attach `waste_token_share_pct`, `merged_prs_per_mtok`, `by_lane`, and `top_token_sinks` (joined with `ValueStore` net deltas so `net_value <= 0` sinks sort first by `total_tokens`) onto `/api/plugins/throughput/v1/value` and `/v1/series`.

### 3.4 Throughput HUD: Waste Share, Merged PRs/Mtok, 3-Way Split & Top Token Sinks (Slice 4)
In `desktop-plugins/throughput/plugin.js` and `plugins/throughput/dashboard/plugin_api.py`:
- **Titlebar chip:** show `ceremony <N>%` (replacing noisy `meta <N>%` that counted merged Hermes infra PRs) and include `product / platform / ceremony` + `waste <N>%` in the chip tooltip.
- **Overview Scorecard:** display **Waste Token Share %** (`↓` is green) and **Merged PRs / Mtok** (`↑` is green) alongside `val/Mtok`.
- **Breakdowns tab:** add:
  1. **By-Lane Efficiency** table (`Lane | Tokens | Waste % | Merged PRs | Net Val | Val/Mtok`).
  2. **Top Token Sinks (24h)** table (`Card | Lane | Tokens | Runs | Net Val | Status`) with one-click jump/override.

### 3.5 Guided Value Calibration Queue (Slice 5)
In `plugins/throughput/value_series.py`, `dashboard/plugin_api.py`, and `desktop-plugins/throughput/plugin.js`:
- Add `GET /api/plugins/throughput/v1/value/calibration-candidates?limit=12` sampling a stratified mix of recent settled cards (high-token `0`-value, low `1–2`, mid `5–6`, high `7–8`, and regression-flagged cards) excluding already-calibrated IDs.
- Render a compact **"Calibrate (N/12)"** badge + quick-rate inline drawer in the Throughput panel's Value tab when `calibration_count < 12`, posting directly to existing `POST /api/plugins/throughput/v1/value/override`.

---

## 4. Implementation Plan (5 Ordered 1-PR Slices)

```mermaid
flowchart LR
  S1["Slice 1: CP /v1/cards/efficiency-ledger"] --> S3["Slice 3: Objective settlement, regressions & ledger join"]
  S2["Slice 2: 3-way product/platform/ceremony taxonomy"] --> S3
  S3 --> S4["Slice 4: HUD Waste %, Merged PRs/Mtok, By-Lane & Sinks"]
  S5["Slice 5: Guided Calibration Queue & Drawer"]
```

| Slice | Repo | Scope (`<= 1,500 LOC` each) | Depends On | Verification |
| --- | --- | --- | --- | --- |
| **1** | `daveey-hermes-control-plane` | `GET /v1/cards/efficiency-ledger` + `LATERAL jsonb_to_record` + plan test | — | `pytest tests/test_cards_efficiency_ledger.py tests/test_cp_query_plans.py` + live hub `curl` |
| **2** | `daveey/hermes-mods` | 3-way `product` / `platform` / `ceremony` taxonomy in `overhead.py`, `cards.py`, `series.py`, `value_store.py`, `value_series.py` | — | `./scripts/test-all --no-core -k throughput` |
| **3** | `daveey/hermes-mods` | Objective `delivery_factor` & regression clawbacks + anti-slicing + efficiency-ledger join in `value_scorer.py`, `value_store.py`, `value_series.py` | Slice 1, Slice 2 | `./scripts/test-all --no-core -k throughput` |
| **4** | `daveey/hermes-mods` | HUD chip `ceremony %`, Scorecard `Waste %` & `Merged PRs/Mtok`, By-Lane & Top Token Sinks tables in `plugin.js` & `plugin_api.py` | Slice 3 | `./scripts/test-desktop-plugins desktop-plugins/throughput/tests/*.test.mjs` + read-only `hermes-desktop-probe` |
| **5** | `daveey/hermes-mods` | `GET /v1/value/calibration-candidates` + Guided Calibration Drawer (`Calibrate N/12`) | — | `./scripts/test-all --no-core -k throughput` + `./scripts/test-desktop-plugins ...` |
