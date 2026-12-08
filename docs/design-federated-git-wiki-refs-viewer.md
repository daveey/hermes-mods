# Design: Read-Only Pure-Git Federated Wiki & Blueprint Viewer (`refs/wiki/*`)

- **Status:** Design proposal (Item 13)
- **Target surfaces:** Hermes Desktop plugin (`plugins/git-wiki/` + `desktop-plugins/git-wiki/`) and `repopt viz` (read-only Wiki & Specs tab)
- **Reference prior art:** `dev.git` `wikilib` — commits `06bcf82` (initial pure-Git wiki engine `scripts/git_wiki.py` + `wikilib/README.md`), `bd1ff8f` (rewriting-category equivalence SCCs, `R_eq`/`R_dir` stats, synthesis link taxa), and `c01fb53` (union-merging `refs/wiki/types/*` and routing type lookups through `_effective_type_maps()`)

---

## 1. Problem Statement

Across multi-repo engineering fleets (`daveey-hermes`, `daveey-hermes-control-plane`, `hermes-mods`, `repoptimizer`, `babybear`, etc.), architecture notes, design specs, operational runbooks, and blueprints face an awkward trade-off:

- **In working trees (`docs/`):** Cross-repo links are brittle, concurrent edits cause rebase/merge-conflict churn, and syncing notes across repositories clutters working directories and PR diffs.
- **In external CMS / databases:** Introduces another stateful service, schema migration burden, backup surface, and auth boundary disconnected from Git commit history.

`wikilib` (`dev.git` `06bcf82`, `bd1ff8f`, `c01fb53`) demonstrates a third path: a **pure-Git Xanadu-style hypertext graph** stored strictly in custom Git refs (`refs/wiki/*` and `refs/notes/wiki/*`) that federates across multiple repositories via standard Git fetch/merge without requiring a CMS database or dirtying working trees.

This document specifies a **strictly read-only** federated Git-wiki and blueprint viewer for **Hermes Desktop** and **`repopt viz`** that consumes `refs/wiki/*` and `refs/notes/wiki/*` directly from Git object stores.

---

## 2. Pure-Git Ref & Object Contract (`wikilib`)

The viewer consumes the exact ref layout defined by `scripts/git_wiki.py` without modifying any source repository:

| Ref Namespace | Object / Tree Contents | Viewer Usage |
| --- | --- | --- |
| `refs/wiki/heads/<slug>` | Commit tree containing `meta.json` (`slug`, `taxon`, `path`, `retired`, `title`, …) and `body.md` | Live node content, taxon badge (`concept`, `claim`, `construction`, `obstruction`, `conjecture`, `synthesis`, `edition`, `discussion`, `evidence`, `handoff`, `source`, `link`), retired-node filtering (`meta.retired === true` skipped). |
| `refs/wiki/tags/<slug>/<ver>` | Annotated tag / commit snapshot | Immutable version history & point-in-time diffing. |
| `refs/wiki/links/<type>/<slug>` | Commit tree containing `meta.json` (`from`, `to`, `type`, …) and `body.md` | First-class typed links with prose rationale. |
| `refs/wiki/link-tags/<lid>/<oid[:12]>` (fallback `refs/wiki/link-tags/<lid>`) | Annotated tag object (`git mktag`) | Link endorsement/provenance metadata and tagger attribution. |
| `refs/wiki/types/<type>` | Commit tree containing `type.json` (`id`, `inverse`, `domains`, `codomains`, `description`) | Typed relation schema and forward/inverse labels (`bridges`, `characterizes`, `transports-to`, `depends-on`, `generalizes`, `refines`, `obstructs`, `repairs`, `formalizes`, `verifies`, `tests`, `derived-from`, `mentions`). |
| `refs/notes/wiki/edges` | Git notes keyed by commit OID; tab-delimited lines: `out\t<canon>\t<t_mode>\t<t_head>\t<via>`, `in\t<inv>\t<f_mode>\t<f_head>\t<via>`, `endpoint-from\t...`, `endpoint-to\t...` | O(1) bidirectional backlink & outgoing-edge lookup per node commit. |
| `refs/notes/wiki/annotations` | Git notes keyed by commit OID | Inline line/span annotations and commentary. |
| `refs/notes/wiki/master-misses` | Git notes log | Knowledge-gap telemetry (topics searched but missing from master index). |
| `refs/wiki/interactions/*` | Union-merged event trees | Read-only display of federated discussion/exception events attached to nodes. |

### 2.1 Union-Merged `refs/wiki/types/*` & `_effective_type_maps()` (`c01fb53`)

When multiple repos federate `refs/wiki/types/*`, independent repositories may extend a link type's allowed `domains` or `codomains` concurrently. Commit `c01fb53` established two invariants the viewer must honor:

1. **Federation union-merge:** Merging divergent `refs/wiki/types/<id>` commits produces a multi-parent commit whose `type.json` takes the ordered union (`dict.fromkeys`) of `DEFAULT_LINK_TYPES` defaults, local `domains`/`codomains`, and remote `domains`/`codomains` (keeping canonical `inverse` and `description` from `DEFAULT_LINK_TYPES` when present). This guarantees fast-forward pushes and prevents one repo from clobbering another repo's type extensions.
2. **Read-time `_effective_type_maps()` fallback:** The viewer never assumes a repo's `refs/wiki/types/*` refs are already migrated to the latest schema. On read, it overlays `DEFAULT_LINK_TYPES` in memory via `_effective_type_maps()` semantics (unioning `domains`/`codomains` and populating both forward and inverse maps) without writing back to the repository.

### 2.2 Equivalence SCCs & Graph Metrics (`bd1ff8f`)

Commit `bd1ff8f` added rewriting-category equivalence strongly connected components (SCCs) and `R_eq` / `R_dir` graph statistics over symmetric/equivalence link taxa (`bridges`, `characterizes`, etc.) versus directed dependency/refinement edges (`depends-on`, `refines`, `obstructs`, `repairs`). The viewer computes or reads these metrics to surface:

- **Equivalence clusters:** Sibling concepts/specs identified as structurally equivalent across repos.
- **`R_eq` / `R_dir` ratio:** Structural health signal showing how tightly specs are cross-linked vs. purely hierarchical.

### 2.3 `ANTIGRAVITY_AGENT=1` Tagger & Author Resolution

In `scripts/git_wiki.py`, commit and annotated-tag (`mktag`) identity resolution explicitly checks `os.environ.get("ANTIGRAVITY_AGENT") == "1"`:

- When `ANTIGRAVITY_AGENT != "1"` and explicit `GIT_AUTHOR_NAME`/`GIT_AUTHOR_EMAIL` are absent, background daemons and sync timers (`wiki_agent_identity`, `git_Ident_env`, `mktag` with `prefer_live=False`) emit a neutral service identity rather than inheriting the human checkout's local `git config user.name`.
- When `ANTIGRAVITY_AGENT=1`, live agent sessions resolve with `prefer_live=True` (honoring explicit agent identity via `agent_identity.resolve_commit_identity` / live Git config).

**Viewer implications:**
- The viewer itself is **strictly read-only** and never writes commits or tags into source repositories (so it never risks misattributing human vs. agent identity).
- When rendering commit/tagger provenance on nodes and `refs/wiki/link-tags/*`, the viewer classifies authorship into three clear badges:
  1. **Agent session** (identities carrying agent provenance / `ANTIGRAVITY_AGENT=1` taggers),
  2. **Human author**, and
  3. **Automated federation / sync** (neutral service identities and `wiki(merge):` multi-parent merge commits), allowing users to filter out merge-plumbing commits when inspecting a node's revision history.

---

## 3. Read-Only Viewer Architecture

### 3.1 Zero Working-Tree Touch & Federated Bare Cache

To guarantee that browsing wiki refs never touches active checkouts or worktrees (especially live deployment checkouts like `/Users/daveey/code/hermes-mods` or `/home/ubuntu/code/<lane>`):

1. **Direct single-repo read mode:** Given any local repository path (bare or non-bare), the reader runs only read-only Git plumbing with `--git-dir` (`git for-each-ref`, `git cat-file --batch`, `git log --no-walk`, `git rev-parse`). It never invokes `git checkout`, `git status`, `git index`, or writes to the working tree.
2. **Federated multi-repo cache mode:** For cross-repo browsing across configured lanes, an optional background refresh job maintains a dedicated bare mirror at `~/.hermes/cache/git-wiki-federation.git` (never inside any source repo):
   - Fetches only non-branch wiki refs per configured repo using non-force refspecs:
     - `refs/wiki/*:refs/remotes/<repo>/wiki/*`
     - `refs/notes/wiki/*:refs/remotes/<repo>/notes/wiki/*`
   - Union-merges `refs/wiki/types/*`, `refs/wiki/interactions/*`, and rebuilds `refs/notes/wiki/edges` inside the bare cache using `wikilib` merge semantics (`c01fb53`).
   - Tags each node in the viewer index with its originating repo(s) (`sources: ["hermes-mods", "daveey-hermes-control-plane", ...]`).

### 3.2 Batched Plumbing & OID-Keyed Caching

Matching `GitWikiStore.batch_cat()` in `scripts/git_wiki.py`:

- **Snapshot load:** One `git for-each-ref --format="%(refname)\t%(objectname)\t%(objecttype)" refs/wiki/ refs/notes/wiki/` call collects all ref OIDs.
- **Cache invalidation:** Compute a lightweight fingerprint (SHA-256 of sorted `(refname, oid)` pairs). If unchanged since the last request, return the in-memory parsed index immediately (sub-millisecond).
- **Batched object read:** On fingerprint change, fetch only unseen `<oid>:meta.json`, `<oid>:body.md`, `<oid>:type.json`, and `refs/notes/wiki/edges` note blobs via a single `git cat-file --batch` subprocess.
- **Guardrails:**
  - Decode URL-encoded `<slug>` parameters *before* validation, rejecting `%00`, newlines (`\r`/`\n`), `..`, `@{`, `.lock` suffixes, and leading/trailing/double slashes.
  - Enforce a strict segment-level slug regex (`^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*$`, rejecting any leading `-` to prevent Git CLI option injection) and verify constructed ref names with `git check-ref-format`.
  - Always pass `--end-of-options` (or `--`) before ref/object arguments in `git log`, `git rev-parse`, and `git for-each-ref`.
  - Enforce per-subprocess timeout (`5s`) and per-blob size cap (`2 MiB`, with truncation notice) so malformed or oversized refs cannot stall the backend.

---

## 4. Hermes Desktop Plugin & `repopt viz` Integration

### 4.1 Hermes Desktop Backend (`plugins/git-wiki/dashboard/plugin_api.py`)

Served under `/api/plugins/git-wiki/*` by `hermes-always-on-backend@<active-port>` (following the same `manifest.json` + `plugin_api.py` pattern as `plugins/inbox/dashboard/` and `plugins/session-panel/dashboard/`):

| Endpoint | Purpose | Response Highlights |
| --- | --- | --- |
| `GET /api/plugins/git-wiki/index` | Catalog of all active (non-retired) nodes, repo sources, taxa counts, effective type maps (`_effective_type_maps`), and `R_eq`/`R_dir` + SCC summary stats. | `{ fingerprint, repos, taxa_counts, types, stats: { node_count, link_count, r_eq, r_dir, scc_count }, nodes: [...] }` |
| `GET /api/plugins/git-wiki/node/<path:slug>` | Full node payload (supports multi-segment slugs): `meta.json`, raw `body.md`, blueprint metadata, outgoing & incoming typed edges from `refs/notes/wiki/edges`, equivalence-class siblings, snapshot tags (`refs/wiki/tags/<slug>/*`), and author/tagger provenance. | `{ slug, repo_sources, meta, body_md, blueprint_url, edges: { out, in }, equiv_scc, snapshots, provenance }` |
| `GET /api/plugins/git-wiki/graph` | Neighborhood (`?root=<slug>&depth=2`) or full graph payload for interactive navigation, filterable by `repo`, `taxon`, and `link_type`. | `{ nodes: [...], edges: [...], sccs: [...] }` |
| `GET /api/plugins/git-wiki/search` | Substring/token search across slug, title, `body.md`, and `meta.json` over the OID-cached snapshot (`?q=...&repo=...&taxon=...`). | `{ query, total, hits: [{ slug, title, taxon, repo_sources, snippet }] }` |
| `GET /api/plugins/git-wiki/blueprint/<path:slug>` | Serves sanitized `.excalidraw.svg` / SVG diagram blobs referenced by blueprint nodes (`Content-Type: image/svg+xml`). | Mandatory server-side SVG sanitization (stripping `<script>`, `on*` handlers, `javascript:` URIs, `<foreignObject>`) **plus** response headers `Content-Security-Policy: sandbox; default-src 'none'; style-src 'unsafe-inline'` and `X-Content-Type-Options: nosniff`. Metadata is served separately via `/node/<path:slug>`. |

All endpoints are `GET`-only (`405 Method Not Allowed` for mutations) and return a clean empty state (`{ repos: [], nodes: [], hint: "No refs/wiki/* found" }`) when no configured repo has wiki refs yet.

### 4.2 Hermes Desktop Frontend (`desktop-plugins/git-wiki/plugin.js`)

Three-pane read-only reader integrated into the Hermes Desktop workspace:

1. **Left Rail (Index & Filters):** Search box, repo filter pills (`All`, `hermes-mods`, `daveey-hermes`, `control-plane`, …), taxon filter chips (`concept`, `construction`, `obstruction`, `handoff`, …), and hierarchical/alphabetical node list.
2. **Center Pane (Reader & Blueprint Canvas):**
   - Renders `body.md` with clickable wiki cross-links (resolving `[[slug]]` and `[label][type:slug]` through `_effective_type_maps()`), Mermaid diagrams, and pan/zoom blueprint sheets rendered via `<img src="/api/plugins/git-wiki/blueprint/...">` or `<iframe sandbox>` (inspired by Throw//Catch `/blueprints` in `theory.git` `d53cebab`).
   - Top metadata strip shows `slug`, `taxon`, originating repo badge(s), commit OID, and version snapshot switcher (`refs/wiki/tags/<slug>/*`).
3. **Right Rail (Typed Graph & Provenance):**
   - **Outgoing & Incoming Backlinks** grouped by canonical link type (`depends-on` / `required-by`, `obstructs` / `obstructed-by`, `repairs` / `repaired-by`, `bridges`, etc.) with one-click navigation.
   - **Equivalence Class (SCC)** siblings when the node belongs to a non-trivial equivalence component.
   - **Git Provenance Drawer:** Commit & `refs/wiki/link-tags/*` tagger history with clear distinction between live `ANTIGRAVITY_AGENT=1` agent edits, human edits, and automated federation merges.

### 4.3 `repopt viz` Integration

`repopt viz` (burndown / DAG / kaizen / ROI visualizer) consumes the exact same read-only Python library (`plugins/git-wiki/reader.py`) to expose a **"Wiki & Specs"** view:

- **Static export mode:** `repopt viz` calls `reader.export_snapshot(repo_paths)` to embed a self-contained JSON payload alongside its existing burndown/DAG data — zero runtime server or database required. Because static HTML exports do not carry HTTP server CSP headers, `export_snapshot()` runs the same server-side SVG sanitizer over any embedded blueprint SVGs and the `repopt viz` UI renders them exclusively inside `<iframe sandbox>` or data-URI `<img>` elements (never raw `innerHTML`) to prevent stored XSS.
- **Cross-linking:** Specs in `docs/specs/` and cards/PRs in the `repopt` DAG can reference `wiki:<slug>` anchors that open directly in the Wiki & Specs drawer, keeping architectural rationale one click away from execution telemetry.

---

## 5. Rollout & Verification Plan

1. **Phase 1 — Core Read-Only Reader (`plugins/git-wiki/reader.py`):**
   - Implement stdlib-only batched Git plumbing (`for-each-ref`, `cat-file --batch`), OID-fingerprint caching, `_effective_type_maps()` union fallback, `refs/notes/wiki/edges` parser, SCC + `R_eq`/`R_dir` computation, and tagger provenance classification.
   - Unit tests building ephemeral `git init --bare` fixtures covering:
     - `refs/wiki/heads/*`, `refs/wiki/links/*`, `refs/wiki/link-tags/*`, `refs/notes/wiki/edges`
     - Divergent `refs/wiki/types/*` union-merge & `_effective_type_maps()` schema upgrade (`c01fb53`)
     - `ANTIGRAVITY_AGENT=1` vs. neutral service tagger provenance classification
     - Zero working-tree mutation assertion (`git status --porcelain` & mtime invariance)
2. **Phase 2 — Hermes Desktop Plugin (`plugins/git-wiki/dashboard/` + `desktop-plugins/git-wiki/`):**
   - Wire `manifest.json` + read-only `plugin_api.py` endpoints and three-pane `plugin.js` reader.
   - Verify live rendering via `~/.hermes/bin/hermes-desktop-probe` against a real repo containing `refs/wiki/*` refs.
3. **Phase 3 — `repopt viz` Tab:**
   - Wire `reader.export_snapshot()` into `repopt viz` static HTML generation and verify cross-links between DAG items and `refs/wiki/heads/*` specs.
