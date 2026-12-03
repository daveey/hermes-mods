# hub-sync

REST over this gateway's [hermes-hub](https://github.com/daveey/hermes-hub) replica (`hub.db`), so the Desktop can
show and act on sessions, Inbox cards and Kanban cards of gateways that are offline right now. Reads are local and
keep working with the hub down; writes are owner requests that queue locally and are sent when the hub is reachable.
Without hermes-hub installed every GET answers `200 {available: false}` with empty lists, and the Desktop surfaces
built on it show nothing extra.

No agent hooks or tools: `register()` is a no-op; everything is `dashboard/plugin_api.py` → `hubview.py`.

When the effective process environment has `HERMES_AURORA_PRIMARY=1` (also `true`,
`yes`, `on`, case-insensitive with surrounding whitespace ignored), the legacy
replica is deliberately disabled: GET views return `available: false` and
`reason: "aurora_primary"`; POST `/request` returns 503 with
`hub-sync disabled: aurora_primary (legacy hub.db is retired)`, without queuing.
The gate compares resolved paths, including symlinked `HERMES_HUB_STATE`; unrelated
SQLite paths such as the worker census ledger remain readable/query-only.

This plugin consumes `os.environ`, not `.env` directly. Hermes CLI/dashboard startup
loads its configured dotenv files via `hermes_cli.env_loader.load_hermes_dotenv`
before serving plugins; the read subprocess inherits that effective environment.
Standalone embedders must export the flag themselves. Throughput also supports
standalone per-root/offline sampling and therefore reparses per-root `.env`; that
fallback is not used here. An unloaded `.env` does not override this process
environment. Restart the serving process after changing its startup environment.

## Endpoints (`/api/plugins/hub-sync`)

| Method | Path | Answer |
|---|---|---|
| GET | `/status` | `{available, gateway, synced_at, stale, gateways:[…], last_error, requests_pending, …}` |
| GET | `/sessions[?gateway=&exclude=a,b&archived=1&limit=]` | `{sessions:[row + gateway/key/version/local/stale/synced_at/pending]}` |
| GET | `/inbox[?gateway=&exclude=&all=1]` | `{items:[…]}` (open/queuing cards unless `all=1`) |
| GET | `/tasks[?gateway=&exclude=&board=&all=1]` | `{tasks:[…]}` |
| GET | `/where/{session_id}` | `{hits:[{gateway, profile, local, stale, synced_at, …}]}` |
| GET | `/session-links/{session_id}[?ids=a,b&origin_profile=work&origin_gateway=laptop]` | `{qualified_origins:true, origin_gateway, origin_profile, tasks:[{id, board, gateway, profile, ownership_state, via, local, stale, …}]}` |
| GET | `/requests` | what this gateway asked other gateways to change |
| POST | `/request` `{gateway, coll, key, action, args?, base_version?}` | `{id, queued_locally, state}`; 400 bad action/args/key shape, 404 unknown gateway, 503 hermes-hub missing |

`GET /sessions?projection=prefetch` keeps only fields present on each final row from:
`activity`, `archived`, `automated`, `gateway`, `hidden`, `id`, `message_count`,
`parent_session_id`, `profile`, `started_at`. Missing fields stay missing and nulls stay null.
Omit `projection` for the unchanged full response. `projection=orchestrator` consumes
an additive owner-produced logical-session contract (client 1.9.71+):
`gateway/info.session_inventory = {version:1, scope:"user-facing", scopes:[…]}`.
Each profile scope carries `profile`, `state` (`complete`, `partial`, `unknown`),
`observed_at`, `total`, `emitted`, `limit`, and `digest`. Source records live under
`session_inventory_record` on the exact `<profile>/<canonical-tip-id>` session key.
The digest is SHA256 of UTF-8 canonical JSON (`sort_keys=True`, separators `,`/`:`)
of those complete projected records sorted by exact `id`, including `outcome.status`.

The owner uses core's logical compression/local-reset listing, filters automation
before the projection cap, and copies stored canonical outcomes without deriving
statuses. User-facing counts at or above the source cap remain partial. Failed
profile reads remain named unknown; an empty successful scope has a digest of `[]`.
The consumer checks all known gateways and their advertised profile census, counts,
digests, exact row identities, source/pull freshness, and pending shared overrides.
Missing/legacy/malformed manifests never certify a short array as complete. Scope
observations expire after 450 seconds; an offline or sleeping source stays unknown,
not zero. The response includes the validated `session_inventory` scopes and named
`status_unknown_ids`; missing, malformed, foreign-identity or incomplete canonical
status also makes `partial` true. No outcome is synthesized or refreshed on demand.

Independent gateway membership is required in the local hermes-mail `config.json`:

```json
{"session_inventory_census": {
  "gateways": ["primary", "laptop"],
  "worker_ledger": "/example/state/worker-scaler.db"
}}
```

`gateways` is a nonempty exact-name declaration for fixed gateways, not a list
inferred from publishers. Without scaling, omit `worker_ledger` and maintain the
list when admitting gateways. With scaling, configure the existing v2 lifecycle
ledger on the authoritative consumer host. The reader opens it read-only and reads
`slot[k='slot'].v` as one JSON snapshot: `version=2`, finite `last_tick` no older
than 180 seconds and no more than 5 seconds in the future, and a nonempty `slots` map.
Every recognized non-FREE slot is expected, including enrollment and drain phases,
as is a FREE slot with a pending lifecycle operation. An absent step defaults to
FREE, matching the producer. The query-only SQLite open may create WAL sidecars,
but never creates a missing database or writes its tables.
Unknown phases, malformed/missing authority, unreadable stores and stale snapshots
keep coverage unknown. No cloud call, provisioning or schema write runs on demand.
A never-published expected gateway gets a named unknown scope instead of silently
disappearing. Static list omissions are not discoverable automatically; scaling
installations must use the ledger. Legacy/full/prefetch consumers are unchanged.

The existing 5000-row response cap still applies after owner projection, with
`inventory_scope: "user-facing"`, `total`, and `has_more`. Legacy display evidence
remains available when authority is absent, always marked partial. Other projection
values return 422.
Filtering, archive/shared overrides, ordering and limits run before field projection. The response
envelope (including unavailable, stale and offline state) is unchanged. Full and projected
polls have separate in-flight reads and snapshots, including warming and stale fallbacks.
This reduces serialized response bytes, not upstream replica decoding. The shared synthetic
Desktop fixture in `tests/fixtures/hub-sync-sessions-prefetch-projection.json` exercises the
actual endpoint and requires at least 50% JSON body-byte reduction; it is not production data
or a production latency measurement.

Own records come from the `published` table (`local: true`), other gateways' from `replica`; `stale` is true when
the last successful hub pull is older than 180 s. `pending` lists this gateway's unsent/unapplied requests for the
record. Allowed actions: sessions `rename{title}`/`archive`/`unarchive`/`pin`/`unpin`; inbox `act{action, input?}`/
`archive`; tasks `create` (key `<profile>/<board>/new`; `<board>/new` is expanded to `default/<board>/new`)/`comment`/`complete`/`block`/`unblock`/`archive`/`assign`.
The other task actions take the key `<profile>/<board>/<id>`, as the replica publishes it. Any other task key shape
(`<board>/<id>`, a bare id) is refused with 400 before anything is queued; the owner gateway would only reject it as
`invalid_task_route` after the request was sent.

Reads run out of the gateway process. Each GET is answered by one of two `hubview_worker.py` children (niced +5)
over a socketpair with 8 MB buffers (not a 64 KB pipe: a 1.35 MB sessions answer then crossed in ~21 reads, each
winning the gateway's GIL back from its busy loop, 0.8-1.7 s under load), and the gateway relays the child's JSON
bytes unchanged. Inside the gateway, hubview's pure-Python
decode held the GIL against the asyncio loop that serves the whole API. At load ~100 on 2026-10-30 that made
`/status` (2 ms of CPU) miss the Desktop's 4 s timeout 338 times in 20 min. If a child dies, hangs (60 s) or fails
to spawn, that read is answered in-process and the children stay off for 30 s. A change to `hubview.py` or the
worker on disk replaces the children on their next read. `HUB_SYNC_INPROC=1` keeps every read in-process. Covered
by `tests/test_read_child.py`.

`published` decode caching compares each row's raw JSON across hub database writes, so an unrelated
replica/meta commit does not re-decode all local sessions and task handoffs. Same-version content
changes, additions, deletions and invalid JSON remain visible on the next read. Covered by
`tests/test_published_decode.py`; the replica's separate seq-based cache is unchanged.

## Consumers

Session links qualify the origin by gateway/profile and the supplied lineage IDs.
Omitted `origin_gateway` means this serving gateway; no origin profile is inferred.
Explicitly foreign origins are excluded. Missing historical origin or owner provenance
is returned as `status: unknown, profile: null, ownership_state: unknown`, never default.
Qualified task keys are `<profile>/<board>/<id>`; historical `<board>/<id>` keys stay unknown.
Unqualified legacy requests remain discovery-only. Replica rows are not authoritative release evidence.

- Fork core (`core/hub-sync-replica.md`): owner lookup via `/where`, the Kanban board's fallback to `/tasks` for an
  unreachable gateway, and offline-marked cached rows in the normal sidebar (`/sessions` + `/request`).
- `desktop-plugins/inbox`: other gateways' open cards via `/inbox`; resolve/archive via `/request`.
- `desktop-plugins/session-tasks`: linked cards on other gateways via `/session-links`.
- `desktop-plugins/session-tasks`: replica session links discover remote/offline cards;
  live owner details classify actionable requests and all mutations stay on that owner.

`/session-links` preserves `block_kind` and `human_request` when present in the
replica, without inferring evidence from prose. **This plugin is not the replica
producer.** The external hermes-hub client's `collect_tasks` and `stage` own the
serialization into `published` and `outbox`. Client 1.4.1 includes and JSON-decodes canonical `human_request` task evidence,
including explicit null on retirement; malformed/non-object JSON becomes null and
legacy schemas omit the field. No event-based reconstruction restores old evidence.
Deploy that client alongside this projection; the projection alone cannot repair an
older producer's omission.

`test_human_request_path.py` calls the actual source producer in a sibling isolated
`hub/` checkout (override with `HERMES_HUB_CLIENT_REAL`) against a throwaway Kanban
database, then verifies its staged JSON from `published` and `outbox`. These are
required passing assertions, not expected failures. No installed/live source,
sync or network request is used.

## Config

- `HERMES_HUB_STATE` — state dir holding `hub.db` (default `~/.local/state/hermes-hub`).
- `HERMES_HUB_CLIENT` — the hermes-hub client module (default `~/.local/share/hermes-mail/hermes_hub.py`; used for `queue_request` / `send_queued`).

## Tests

```
cd ~/code/hermes-mods
uv run --with pytest --with fastapi --with httpx python -m pytest -q -p no:cacheprovider plugins/hub-sync/tests
```

`tests/fake_hermes_hub.py` builds a throwaway `hub.db`; `test_real_client.py` exercises the installed client when
present and skips otherwise.
