/**
 * Session Mentions — @-mention, read, and message sessions on ANY connected gateway.
 *
 * 1. Typeahead. In the composer:
 *      @photo        sessions on every connected gateway whose title matches
 *      @photo-gal    "-", "_", "." act as spaces (the @ token can't hold a space)
 *      @session:     the most recent sessions
 *    Sessions on the active gateway insert `@session:<profile>/<id>`; sessions on another
 *    gateway insert `@session:<profile>@<gateway>/<id>`. This Mac's own connection is named by its
 *    device name (backend config `session_mentions.device_name`, else the hostname), never the
 *    ambiguous `this-device` (every Desktop calls its own Mac that).
 * 2. Referencing. The agent resolves cross-gateway links with the `cross_session` tool
 *    (agent plugin ~/.hermes/plugins/session-mentions); this plugin is its courier.
 * 3. Sending. `/tell @session:… <message>` delivers <message> into that session as a new turn.
 * 4. Agent messaging. Courier loop: drains `cross_session` requests from every connected
 *    gateway that has the agent plugin (GET /api/plugins/session-mentions/outbox, with this Mac's
 *    device name + every gateway name it can reach, so a request for one Mac goes to that Mac),
 *    performs list/read/send on the target gateway's own connection (routed RPCs name the target
 *    profile), posts the result back.
 *
 * 5. Kanban tasks. `@task:` / `@<title words>` / `@t_1a2b` complete tasks from every board on
 *    every gateway, inserting `@task:<board>/<id>` (this gateway) or
 *    `@task:<board>@<gateway>/<id>`. The courier also serves the agent's `cross_task` tool
 *    (task_list / task_read / task_comment over each gateway's kanban REST router).
 *
 * Also repairs the core composer's doubled `@session:` prefix (core's @ popover only splits
 * kind from value for file|folder|url|image|tool|git).
 */

import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'

const PLUGIN_ID = 'session-mentions'
const STALE_MS = 60_000
const MAX_MATCHES = 8
const MAX_RECENT = 15
// The courier's tick (on a worker, see register). What it sends per connection depends on whether that gateway's
// outbox pushes (`plugin.session-mentions.outbox`) reach this window:
//  - push-live (a push or 20 s heartbeat attributed to it within PUSH_STALE_MS): drain on each push, at once, plus a
//    safety drain every SAFETY_POLL_MS; between drains a /ping?courier=… every COURIER_PING_MS keeps this courier's
//    couriers/<device>.json fresh (the gateway calls a courier gone after 20 s, see courier-liveness.test.mjs).
//    A push lost while push-live (a socket reconnect) is covered by the gateway, not the safety drain: it re-pushes
//    every 5 s while an unclaimed request is under 30 s old, and its heartbeat carries `pending`, which drains too;
//  - otherwise (a backend without the push, or pushes that do not reach this window: its socket is not open): drain
//    every COURIER_INTERVAL_MS, as before.
const COURIER_INTERVAL_MS = 3_000
export const SAFETY_POLL_MS = 60_000
export const PUSH_STALE_MS = 60_000 // three missed 20 s heartbeats
export const COURIER_PING_MS = 8_000
const PING_TIMEOUT_MS = 5_000
export const OUTBOX_EVENT = 'plugin.session-mentions.outbox'
const UNSUPPORTED_BACKOFF_MS = 5 * 60_000
// A failed drain retries soon: the gateway calls this Mac's courier gone after 20 s without a drain
// (user-terminal COURIER_FRESH_S), so a backoff at or above that turns ONE timed-out GET (a loaded
// Mac) into "no Hermes Desktop connected" for the remote agent. Pinned by courier-liveness.test.mjs.
const ERROR_BACKOFF_MS = 5_000
// Liveness beat: the gateway treats its home courier as gone after 20 s of silence (relay_files.HOME_FRESH_SECONDS).
// About half that, so one failed beat (HOME_BEAT_TIMEOUT_MS) retried on the next tick still lands inside the window:
// 8 + 3 (tick) + 5 (timeout) + 3 (tick) = 19 s. One POST to this Mac's own gateway only.
export const HOME_BEAT_MS = 8_000
const HOME_BEAT_TIMEOUT_MS = 5_000
const HOME_COURIER_ID = 'home-courier'
const FORWARD_PICKUP_MS = 20_000
const FORWARD_POLL_MS = 1_500
// Longest a forwarded send without a reply wait takes to answer (forwardSend's own deadline).
const FORWARD_ROUND_MS = FORWARD_PICKUP_MS + 90_000
// Core's lease refusal (tui_gateway/session_lifecycle.py::_durable_owner_refusal, answered by
// methods_prompt.py::_slot_refusal as JSON-RPC 4090 with data.reason): the turn was never admitted.
// The wording changed from "open in another" to "active in another" Hermes window; match both.
const OWNER_REFUSAL_RE = /(?:open|active) in another Hermes window|SESSION_NOT_OWNED|not owned by this runtime/i
// data.reason values that say nothing was admitted. NOT the code alone: 4090 also carries
// SESSION_OWNER_UNCONFIRMED ("may already be queued there"), which must never be re-sent.
const OWNER_REFUSAL_REASONS = new Set(['SESSION_NOT_OWNED', 'SESSION_OWNER_BUSY'])
// A refused send that asked for it (`retry_busy`) is re-submitted for a while: the other backend's turn usually
// ends within minutes. The window is the sender's (plugins/session-mentions `SEND_BUSY_RETRY`, sent as
// `retry_busy_seconds`), capped here; core cuts a tool call at 420 s, so the sender cannot wait much longer.
export const OWNER_RETRY_WINDOW_S = 300
export const OWNER_RETRY_FIRST_MS = 5_000
export const OWNER_RETRY_MAX_MS = 30_000
// A re-submit's own RPC timeout: started at the window's end at the latest, it still answers inside the
// sender's grace (`SEND_RETRY_GRACE`, 60 s).
const OWNER_RETRY_SUBMIT_TIMEOUT_MS = 45_000
// A send's reply wait ends this long before the sender's whole wait (`total_wait_seconds`) does: the last
// 3 s poll, reading the transcript and posting the result.
export const REPLY_MARGIN_S = 10
// A reply poll: a 3 s pause, then session.resume and the transcript read, each up to 30 s. Under a sender's whole
// wait those timeouts shrink to the time left before it ends; with less than REPLY_POLL_MIN_MS left, polling stops.
const REPLY_POLL_PAUSE_MS = 3_000
const REPLY_POLL_READ_MS = 30_000
const REPLY_POLL_MIN_MS = 3_000
// The tool takes back a request no Desktop claimed within its PICKUP_TIMEOUT (plugins/session-mentions): the most a
// claimed request can have waited before this Desktop saw it, when the gateway cannot say how long it did.
export const MAX_PICKUP_DELAY_S = 30
// How far this Mac's clock may run behind the gateway's before a created_at after the claim stops reading as a
// near-instant pickup (claimDelaySeconds).
const CLOCK_SLACK_S = 2
// A forwarded send's far courier must have posted its result this long before this Desktop's own wait ends: the
// next FORWARD_POLL_MS poll plus reading that status.
export const FORWARD_RESULT_MARGIN_S = 5
// The forward's /enqueue POST timeout: the far gateway counts the request's age only from when it lands there.
export const FORWARD_ENQUEUE_TIMEOUT_S = 15

// One per register(): dispose ends its waits, so a disabled or reloaded plugin stops re-submitting.
const newInstance = () => ({ disposed: false, wake: new Set() })
let instance = newInstance()
const disposeInstance = inst => {
  inst.disposed = true
  for (const wake of [...inst.wake]) wake()
}
/** Sleep `ms`, or until `inst` is disposed. */
const pause = (inst, ms) =>
  new Promise(resolve => {
    if (inst.disposed) return resolve()
    const done = () => {
      clearTimeout(timer)
      inst.wake.delete(done)
      resolve()
    }
    const timer = setTimeout(done, ms)
    inst.wake.add(done)
  })

/** True when a `prompt.submit` rejection is core's ownership refusal (the turn was never admitted). The host
 *  rejects with core's JsonRpcGatewayError (`code`, `data.reason`); a structured reason decides alone, and
 *  only an error without one is judged by its message. */
export function isOwnerRefusal(error) {
  const reason = error?.data?.reason
  if (typeof reason === 'string' && reason) return OWNER_REFUSAL_REASONS.has(reason)
  return OWNER_REFUSAL_RE.test(String(error?.message || error))
}
const HIDDEN_SOURCES = new Set(['cron', 'kanban', 'tool', 'oneshot', 'subagent'])

// ── small utils ──────────────────────────────────────────────────────────────

export const slug = text =>
  String(text || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

export function ago(seconds, now = Date.now()) {
  if (!seconds) return ''
  const s = Math.max(0, Math.round(now / 1000 - seconds))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  if (s < 86400 * 30) return `${Math.floor(s / 86400)}d ago`
  return `${Math.floor(s / (86400 * 30))}mo ago`
}

export function rowLabel(row) {
  const title = (row.title || '').trim()
  if (title) return title
  const preview = (row.preview || '').trim().replace(/\s+/g, ' ')
  return preview ? `${preview.slice(0, 60)}${preview.length > 60 ? '…' : ''}` : `Untitled · ${String(row.id).slice(0, 8)}`
}

const tokenize = text =>
  String(text || '')
    .toLowerCase()
    .split(/[\s\-_.:/]+/)
    .filter(Boolean)

/** 0 = no match; higher is better. Every query token must hit the title (word-prefix beats
 *  substring, which may start mid-word); preview, gateway name, and id are weaker fallbacks. */
// Typeahead scores every cached row (tens of thousands across gateways) on each keystroke, so
// each row's lowercased/tokenized fields are computed once and kept until the row object goes.
const prepCache = new WeakMap()
function prepared(row) {
  let p = prepCache.get(row)
  if (!p) {
    p = {
      title: (row.title || '').toLowerCase(),
      // ' w1 w2 …': `includes(' ' + t)` is a word-prefix test without a closure per word.
      words: ` ${tokenize(row.title).join(' ')}`,
      preview: (row.preview || '').toLowerCase(),
      gw: ` ${tokenize(row._gwLabel).join(' ')}`,
      id: String(row.id).toLowerCase()
    }
    prepCache.set(row, p)
  }
  return p
}
let lastQuery = { raw: null, tokens: [] }
const queryTokens = query => {
  if (lastQuery.raw !== query) lastQuery = { raw: query, tokens: tokenize(query) }
  return lastQuery.tokens
}

export function score(row, query, { noPreview = false } = {}) {
  const q = queryTokens(query)
  if (!q.length) return 0
  const { title, words, gw, id } = prepared(row)
  const preview = noPreview ? '' : prepared(row).preview
  let total = 0
  for (const t of q) {
    if (words.includes(` ${t}`)) total += 3
    else if (t.length >= 2 && title.includes(t)) total += 2 // mid-word: `ahead` → "typeahead"
    else if (gw.includes(` ${t}`)) total += 1
    else if (t.length >= 3 && preview.includes(t)) total += 1
    else if (id.startsWith(t)) total += 1
    else return 0
  }
  if (title.startsWith(q.join(' '))) total += 2
  return total
}

// ── gateways (Desktop connection registry) ───────────────────────────────────

let connCache = { at: 0, rows: [] }

export function gatewayKeys(conns, device = null, registry = {}) {
  // Prefer the slugged label (`nous-1`); fall back to the id when labels collide. This Mac's own
  // connection (kind local, labelled "This device" on EVERY Mac) is keyed by its device name
  // (`macbook`) once known: a `@this-device` ref handed to an agent on a shared gateway names
  // whichever Desktop happens to drain it.
  // `registry` maps connection id -> that gateway's hermes-hub registry name (its /ping `gateway`).
  // Hermes writes cross-gateway links with it (`@task:default@hub/t_..` for the `hub-ec2`
  // connection), so it is an extra alias; findGateway still prefers exact id/key/label matches.
  const name = c => (c.kind === 'local' && device?.device ? device.device : slug(c.label))
  const counts = new Map()
  for (const c of conns) counts.set(name(c), (counts.get(name(c)) || 0) + 1)
  return conns.map(c => {
    const key = name(c) && counts.get(name(c)) === 1 ? name(c) : c.id
    const own = slug(registry?.[c.id])
    if (c.kind === 'local' && device?.device) {
      return { ...c, key, device: device.device, aliases: [...new Set([...(device.aliases || []), ...(own ? [own] : [])])] }
    }
    return own ? { ...c, key, aliases: [own] } : { ...c, key }
  })
}

// Each gateway's registry name, from its own session-mentions /ping. A gateway without the agent
// plugin (or the hub client) reports none; a failed ping keeps the last known name.
const registryCache = new Map() // connection id -> { at, ttl, name }
const REGISTRY_TTL_MS = 10 * STALE_MS
const REGISTRY_RETRY_MS = 5 * STALE_MS

function noteRegistryName(connectionId, ping) {
  if (!ping) return
  registryCache.set(connectionId, { at: Date.now(), ttl: REGISTRY_TTL_MS, name: slug(ping.gateway) })
}

// Aggregate discovery is owned by the primary Aurora gateway. Secondary
// connections remain available for explicit deep links/couriers, never fanout.
export function primaryGateway(conns) {
  return conns.find(c => c.primary) || conns[0] || FALLBACK_CONNS[0]
}

async function registryNames(conns) {
  await Promise.all(
    conns.map(async c => {
      const hit = registryCache.get(c.id)
      if (hit && Date.now() - hit.at < hit.ttl) return
      const ping = await api(c.id, `/api/plugins/${PLUGIN_ID}/ping`, { timeoutMs: 3_000 }).catch(() => null)
      if (ping) noteRegistryName(c.id, ping)
      else registryCache.set(c.id, { at: Date.now(), ttl: REGISTRY_RETRY_MS, name: hit?.name || '' })
    })
  )
  return Object.fromEntries([...registryCache].filter(([, v]) => v.name).map(([id, v]) => [id, v.name]))
}

// This Mac's courier name, from its own backend's /ping (config `session_mentions.device_name`,
// else the hostname). null until known, or on a backend that predates targeting.
let deviceCache = { at: 0, info: null }

async function deviceInfo(conns) {
  if (deviceCache.info && Date.now() - deviceCache.at < 10 * STALE_MS) return deviceCache.info
  const home = conns.find(c => c.kind === 'local')
  if (!home) return null
  const ping = await api(home.id, `/api/plugins/${PLUGIN_ID}/ping`, { timeoutMs: 8_000 }).catch(() => null)
  noteRegistryName(home.id, ping)
  let device = slug(ping?.device)
  let aliases = (ping?.aliases || []).map(slug).filter(Boolean)
  if (!device && ping) {
    // Backend still serving the pre-targeting routes (mounted once per process): the hostname is
    // always one of the device's aliases, so refs minted now keep resolving after its restart.
    const stats = await api(home.id, '/api/system/stats', { timeoutMs: 8_000 }).catch(() => null)
    device = slug(String(stats?.hostname || '').split('.')[0])
  }
  deviceCache = { at: Date.now(), info: device ? { device, aliases: [...new Set([device, ...aliases])] } : deviceCache.info }
  return deviceCache.info
}

/** Every name this Desktop can resolve to a connection (sent as `reach` when draining). */
export function reachNames(conns) {
  const out = new Set()
  for (const c of conns) {
    for (const n of [c.key, c.id, slug(c.label), ...(c.aliases || [])]) {
      const s = slug(n)
      if (s && s !== 'this-device' && s !== 'local') out.add(s)
    }
  }
  return [...out].sort()
}

const FALLBACK_CONNS = [{ id: 'local', label: 'This device', kind: 'local', primary: true }]

async function connections(force = false, primaryOnly = false) {
  if (!force && Date.now() - connCache.at < STALE_MS && connCache.rows.length && (primaryOnly || deviceCache.info)) return connCache.rows
  try {
    const rows = typeof host.connections === 'function' ? await host.connections() : []
    const list = (Array.isArray(rows) ? rows : [])
      .filter(r => r && r.id)
      .map(r => ({ id: String(r.id), label: String(r.label || r.name || r.id), kind: String(r.kind || ''), primary: !!r.primary }))
    const base = list.length ? list : FALLBACK_CONNS
    // Discovery is canonical; physical courier identity is a separate path.
    if (primaryOnly) {
      connCache = { at: Date.now(), rows: gatewayKeys(base, deviceCache.info) }
      return connCache.rows
    }
    const device = await deviceInfo(base).catch(() => null)
    const registry = await registryNames(base).catch(() => ({}))
    connCache = { at: Date.now(), rows: gatewayKeys(base, device, registry) }
  } catch {
    if (!connCache.rows.length) connCache = { at: Date.now(), rows: gatewayKeys(FALLBACK_CONNS) }
  }
  return connCache.rows
}

function activeConnectionId(conns = connCache.rows) {
  let id = null
  try {
    id = host.state.connectionId?.get?.() || null
  } catch {
    /* optional */
  }
  return id || conns.find(c => c.primary)?.id || conns[0]?.id || 'local'
}

export function findGateway(conns, name) {
  const n = String(name || '').trim().toLowerCase()
  if (!n) return null
  return (
    conns.find(c => c.id.toLowerCase() === n || c.key.toLowerCase() === n || slug(c.label) === slug(n)) ||
    conns.find(c => (c.aliases || []).includes(slug(n))) ||
    null
  )
}

// ── session refs ─────────────────────────────────────────────────────────────

/** `@session:<profile>/<id>` relative to `relativeTo` (a connection id); qualified with
 *  `@<gateway key>` when the session lives on another gateway. */
export function sessionRef({ connectionId, profile, sessionId }, relativeTo, conns) {
  // Profile names never contain `@`; a row labelled `default@mac-mini` (a qualified
  // ref that leaked into Desktop routing) must not stack a second `@mac-mini`.
  const p = String(profile || '').split('@')[0].trim() || 'default'
  if (!connectionId || connectionId === relativeTo) return `@session:${p}/${sessionId}`
  const gw = conns.find(c => c.id === connectionId)
  return `@session:${p}@${gw ? gw.key : connectionId}/${sessionId}`
}

/** Parse `@session:<profile>[@<gateway>]/<id>` (optionally backtick/quote fenced, optionally
 *  with a doubled `@session:` prefix), `<gateway>:<id>`, or a bare id. Unqualified refs belong
 *  to `origin`. Returns {connectionId, profile, sessionId} or {error}. */
export function parseRef(raw, origin, conns) {
  let text = String(raw || '').trim()
  text = text.replace(/^@session:/, '').replace(/^[`"']|[`"']$/g, '').replace(/^@session:/, '').trim()
  if (!text) return { error: 'empty session reference' }

  let gateway = null
  let profile
  let sessionId

  const slash = text.indexOf('/')
  if (slash !== -1) {
    let head = text.slice(0, slash)
    sessionId = text.slice(slash + 1).trim()
    const at = head.indexOf('@')
    if (at !== -1) {
      // `default@mac-mini@mac-mini` (stacked qualifier) still names one gateway.
      gateway = head.slice(head.lastIndexOf('@') + 1)
      head = head.slice(0, at)
    }
    profile = head || 'default'
  } else {
    const colon = text.indexOf(':')
    if (colon !== -1) {
      gateway = text.slice(0, colon)
      sessionId = text.slice(colon + 1).trim()
    } else {
      sessionId = text
    }
    profile = undefined
  }

  if (!sessionId) return { error: `no session id in "${raw}"` }
  let connectionId = origin
  if (gateway) {
    const gw = findGateway(conns, gateway)
    if (!gw) return { error: `unknown gateway "${gateway}" — connected: ${conns.map(c => c.key).join(', ')}` }
    connectionId = gw.id
  }
  return { connectionId, profile, sessionId }
}

// ── REST / RPC per gateway ───────────────────────────────────────────────────

function api(connectionId, path, opts = {}) {
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!bridge) return Promise.reject(new Error('Hermes desktop bridge unavailable'))
  return bridge({ path, method: opts.method, body: opts.body, connectionId: connectionId || 'local', timeoutMs: opts.timeoutMs || 30_000 })
}

const enc = encodeURIComponent

// Per-connection session rows for typeahead/list.
const rowCache = new Map() // connectionId -> {at, rows}
const rowInflight = new Map()
const rowErrors = new Map() // connectionId -> last fetch error message

// ── change notification (core re-asks an open @ popover) ─────────────────────

const listeners = new Set()
let notifyTimer = null

/** Core's `subscribe` hook: called when cached rows or fetch errors change, so a popover
 *  already open on `@the` re-asks instead of keeping what it had on the last keystroke. */
export function subscribeRows(onChange) {
  listeners.add(onChange)
  return () => listeners.delete(onChange)
}

function notifyChanged() {
  if (notifyTimer) return
  notifyTimer = setTimeout(() => {
    notifyTimer = null
    for (const fn of [...listeners]) {
      try {
        fn()
      } catch {
        /* a broken listener must not stop the others */
      }
    }
  }, 30)
}

// ── warm start (rows survive a reload; the first popover isn't empty) ────────

const WARM_KEY = 'hermes.session-mentions.warm.v1'
const WARM_MAX_ROWS = 3_000 // per connection and kind; slim rows are ~200 B
const WARM_SAVE_MS = 1_000
let warmTimer = null

const safeStorage = () => {
  try {
    return globalThis.localStorage || null
  } catch {
    return null
  }
}

/** Only what typeahead needs: score() reads title/preview/_gwLabel/id, sessionItems the rest. */
export function slimSessionRow(r) {
  return {
    id: r.id,
    title: r.title || '',
    preview: String(r.preview || '').slice(0, 120),
    profile: r.profile || '',
    last_active: r.last_active || 0,
    started_at: r.started_at || 0,
    message_count: r.message_count || 0,
    _conn: r._conn,
    _gwLabel: r._gwLabel,
    _gwKey: r._gwKey
  }
}

/** Serialize both caches. Exported for tests. */
export function saveWarm(storage = safeStorage()) {
  if (!storage) return false
  const pack = (cache, slim) => {
    const out = {}
    for (const [id, { rows }] of cache) if (rows?.length) out[id] = rows.slice(0, WARM_MAX_ROWS).map(slim)
    return out
  }
  try {
    storage.setItem(WARM_KEY, JSON.stringify({ v: 1, at: Date.now(), sessions: pack(rowCache, slimSessionRow), tasks: pack(taskCache, r => r) }))
    return true
  } catch {
    return false // quota or private mode: warm start is a convenience
  }
}

/** Seed both caches from storage as already-stale, so the next provide() refreshes them. */
export function loadWarm(storage = safeStorage()) {
  if (!storage) return 0
  let data
  try {
    data = JSON.parse(storage.getItem(WARM_KEY) || 'null')
  } catch {
    return 0
  }
  if (!data || data.v !== 1) return 0
  let n = 0
  for (const [cache, rows] of [[rowCache, data.sessions], [taskCache, data.tasks]]) {
    for (const [id, list] of Object.entries(rows || {})) {
      if (!Array.isArray(list) || cache.has(id)) continue
      cache.set(id, { at: 0, rows: list, warm: true })
      n += list.length
    }
  }
  return n
}

function scheduleWarmSave() {
  if (warmTimer) return
  warmTimer = setTimeout(() => {
    warmTimer = null
    saveWarm()
  }, WARM_SAVE_MS)
}

/** Gateways a popover should mention: still loading with nothing cached, or failing. */
export function fetchStatus(cache, inflight, errors, conns) {
  const label = id => conns.find(c => c.id === id)?.label || id
  const loading = conns.filter(c => inflight.has(c.id) && !cache.get(c.id)?.rows?.length).map(c => c.label)
  const failed = [...errors].map(([id, error]) => ({ label: label(id), error }))
  return { loading, failed }
}

/** Stamp each row with the gateway that OWNS it. Desktop's `hermes:api` answers a
 *  connection-pinned `/api/profiles/sessions?profile=all` with the ALL-gateways
 *  aggregate once that gateway is pooled: every row from a registry gateway carries
 *  `connection_id`, rows from the primary (base) aggregate carry none. Trusting the
 *  requesting connection instead labelled every local session as living on each
 *  remote gateway too (triplicated typeahead, `@session:…@nous-1/<id>` refs that 404). */
export function tagRows(rows, requested, conns = []) {
  const primary = conns.find(c => c.primary)?.id || 'local'
  return (Array.isArray(rows) ? rows : [])
    .filter(r => r && r.id && !HIDDEN_SOURCES.has(String(r.source || '').toLowerCase()) && !r.hidden)
    .map(r => {
      const ownerId = String(r.connection_id || '').trim() || primary
      const owner = conns.find(c => c.id === ownerId) || (ownerId === requested.id ? requested : null) || { id: ownerId, label: ownerId, key: ownerId }
      return { ...r, _conn: owner.id, _gwLabel: owner.label, _gwKey: owner.key || owner.id }
    })
}

/** One row per (gateway, profile, id): the same aggregate comes back from every pinned request. */
export function dedupeRows(rows) {
  const seen = new Set()
  const out = []
  for (const r of rows) {
    const k = `${r._conn}|${r.profile || 'default'}|${r.id}`
    if (seen.has(k)) continue
    seen.add(k)
    out.push(r)
  }
  return out
}

const SESSION_PAGE = 500 // the endpoint's max page size
const MAX_SESSION_ROWS = 5_000

/** Every user-facing session, not just the most recent page. Hidden sources (kanban workers,
 *  oneshots, …) are excluded SERVER-side: they were ~93% of each page, so a 300-row page held
 *  only ~20 real chats and a week-old one could not be @-mentioned at all. */
export async function fetchAllSessionPages(connectionId, request = api) {
  const out = []
  const exclude = [...HIDDEN_SOURCES].join(',')
  for (let offset = 0; offset < MAX_SESSION_ROWS; offset += SESSION_PAGE) {
    let res
    try {
      res = await request(
        connectionId,
        `/api/profiles/sessions?limit=${SESSION_PAGE}&offset=${offset}&order=recent&profile=all&min_messages=1&archived=exclude&exclude_sources=${exclude}`
      )
    } catch (error) {
      if (!out.length) throw error
      break // keep the pages we have; the next refresh retries
    }
    const page = Array.isArray(res?.sessions) ? res.sessions : []
    out.push(...page)
    const total = Number(res?.total)
    if (page.length < SESSION_PAGE || (Number.isFinite(total) && offset + page.length >= total)) break
  }
  return out
}

function fetchRows(conn, force = false) {
  const cached = rowCache.get(conn.id)
  if (!force && cached && Date.now() - cached.at < STALE_MS) return Promise.resolve(cached.rows)
  if (rowInflight.has(conn.id)) return rowInflight.get(conn.id)
  const p = fetchAllSessionPages(conn.id)
    .then(sessions => {
      const rows = tagRows(sessions, conn, connCache.rows)
      rowCache.set(conn.id, { at: Date.now(), rows })
      rowErrors.delete(conn.id)
      notifyChanged()
      scheduleWarmSave()
      return rows
    })
    .catch(error => {
      // Keep stale rows; retry after a short backoff.
      rowErrors.set(conn.id, String(error?.message || error).slice(0, 300))
      const old = rowCache.get(conn.id)
      rowCache.set(conn.id, { at: Date.now() - STALE_MS + 10_000, rows: old?.rows || [] })
      notifyChanged()
      return old?.rows || []
    })
    .finally(() => rowInflight.delete(conn.id))
  rowInflight.set(conn.id, p)
  notifyChanged() // a cold gateway's "Loading…" row appears
  return p
}

async function allRows(force = false) {
  const conns = await connections(force, true)
  const lists = [await fetchRows(primaryGateway(conns), force)]
  return dedupeRows(lists.flat())
}

// Merged + deduped rows, rebuilt only when some connection's row list is replaced: provide()
// runs on every keystroke and re-merging ~30k rows each time cost tens of ms.
let mergedRows = { lists: [], rows: [] }
function cachedRows() {
  const lists = [...rowCache.values()].map(e => e.rows)
  if (lists.length === mergedRows.lists.length && lists.every((l, i) => l === mergedRows.lists[i])) return mergedRows.rows
  const out = []
  for (const rows of lists) out.push(...rows)
  mergedRows = { lists, rows: dedupeRows(out) }
  return mergedRows.rows
}

// While someone types @ and sessions keep changing, re-read the list at most this often.
export const TYPING_REFRESH_MIN_MS = 5_000

// Set by register(): refreshes the active connection now if a sessions.changed is pending.
let flushPendingChange = () => {}

function refreshStale() {
  void connections(false, true).then(conns => void fetchRows(primaryGateway(conns)))
}

async function routeFor(connectionId, profile) {
  if (typeof host.profileRoutes !== 'function') throw new Error('this Desktop build cannot route to other gateways')
  const routes = (await host.profileRoutes()) || []
  const onConn = routes.filter(r => r && r.connectionId === connectionId)
  const p = profile || 'default'
  return onConn.find(r => r.targetProfile === p) || null
}

async function readTranscript({ connectionId, profile, sessionId }, limit = 40, timeoutMs = undefined) {
  const q = `limit=${Math.max(1, Math.min(200, limit))}&order=latest${profile ? `&profile=${enc(profile)}` : ''}`
  const [meta, page] = await Promise.all([
    api(connectionId, `/api/sessions/${enc(sessionId)}${profile ? `?profile=${enc(profile)}` : ''}`, { timeoutMs }).catch(() => null),
    api(connectionId, `/api/sessions/${enc(sessionId)}/messages?${q}`, { timeoutMs })
  ])
  const messages = (Array.isArray(page?.messages) ? page.messages : [])
    .filter(m => (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string' && m.content.trim())
    .map(m => ({ id: m.id, role: m.role, at: m.timestamp, content: m.content.length > 4000 ? `${m.content.slice(0, 4000)}…[truncated]` : m.content }))
  return { title: meta?.title || '', profile: page?.profile || profile || 'default', session_id: page?.session_id || sessionId, messages }
}

/** The text a transcript row carries ('' for a non-text row). */
function rowText(m) {
  const c = m?.content
  if (typeof c === 'string') return c
  return Array.isArray(c) ? c.filter(p => p && p.type === 'text' && typeof p.text === 'string').map(p => p.text).join(' ') : ''
}

/** Keep only what an approval check reads from one row: role, typing fields, provenance flags and the text
 *  (user rows: head; assistant rows: head + tail, where a closing ask sits). Truthy `_`-fields ride along as
 *  `true` so the reader's provenance test fails closed on them. */
export function slimAuthorityRow(m) {
  const text = rowText(m)
  const cut = m.role === 'user'
    ? text.slice(0, AUTHORITY_USER_CHARS)
    : (text.length > AUTHORITY_HEAD_CHARS + AUTHORITY_TAIL_CHARS
        ? `${text.slice(0, AUTHORITY_HEAD_CHARS)}\n…\n${text.slice(-AUTHORITY_TAIL_CHARS)}` : text)
  const out = { id: m.id, role: m.role, content: cut }
  for (const k of ['display_kind', 'observed', 'timestamp', 'display_metadata']) if (m[k] != null && m[k] !== '') out[k] = m[k]
  for (const k of Object.keys(m)) if (k.startsWith('_') && m[k]) out[k] = true
  return out
}

/** The pairs a spend-approval check needs from a whole display transcript, in order: every user row, plus the
 *  LAST assistant text row (or observed/summary row) before each user row. That is all `answered_asks` (coach
 *  compute_envelope) reads: the nearest assistant text before a typed yes. */
export function authorityRows(messages) {
  const out = []
  let pending = null
  for (const m of messages || []) {
    if (!m || (m.role !== 'user' && m.role !== 'assistant')) continue
    if (m.role === 'assistant') {
      if (rowText(m).trim() || m.observed) pending = m
      continue
    }
    if (pending) out.push(slimAuthorityRow(pending))
    pending = null
    out.push(slimAuthorityRow(m))
  }
  return out
}

export const AUTHORITY_PAGE = 500
export const AUTHORITY_MAX_PAGES = 20
const AUTHORITY_USER_CHARS = 2000
const AUTHORITY_HEAD_CHARS = 300
const AUTHORITY_TAIL_CHARS = 6000

/** A session's whole display transcript (compaction history included, rewound rows not), slimmed to
 *  `authorityRows`. Hub Kanban workers read their card's origin chat with it (coach compute_authority). A
 *  transcript longer than AUTHORITY_MAX_PAGES pages is an error, never a partial read. */
export async function readAuthorityTranscript({ connectionId, profile, sessionId }, request = api) {
  const rows = []
  for (let page = 0; page < AUTHORITY_MAX_PAGES; page++) {
    const q = `limit=${AUTHORITY_PAGE}&offset=${page * AUTHORITY_PAGE}&order=oldest&include_compacted=true` +
      `&inline_images=false${profile ? `&profile=${enc(profile)}` : ''}`
    const res = await request(connectionId, `/api/sessions/${enc(sessionId)}/messages?${q}`)
    const got = Array.isArray(res?.messages) ? res.messages : []
    rows.push(...got)
    if (got.length < AUTHORITY_PAGE) {
      return { ok: true, profile: res?.profile || profile || 'default', session_id: res?.session_id || sessionId,
               total: rows.length, messages: authorityRows(rows) }
    }
  }
  return { ok: false, error: `transcript longer than ${AUTHORITY_PAGE * AUTHORITY_MAX_PAGES} rows` }
}

/** The busy-retry window (seconds) a relayed send asked for: only a request that opts in (`retry_busy`, set by the
 *  cross_session tool) has one, capped at OWNER_RETRY_WINDOW_S and at the request's TTL. 0 = answer the first
 *  refusal at once: other senders (the Slack follower, chat close-out) have their own fallback, and a forwarded
 *  request's forwarding Desktop tries its own route next and only waits FORWARD_PICKUP_MS + 90 s. */
export function busyRetrySeconds(req) {
  if (!req || req.retry_busy !== true || req.forwarded) return 0
  const asked = Number(req.retry_busy_seconds)
  const ttl = Number(req.ttl)
  return Math.max(0, Math.min(OWNER_RETRY_WINDOW_S, asked > 0 ? asked : OWNER_RETRY_WINDOW_S, ttl > 0 ? ttl : OWNER_RETRY_WINDOW_S))
}

/** Until when (epoch ms) a relayed send may be re-submitted after core's ownership refusal, counted from when
 *  THIS Desktop claimed it (its own clock; the gateway's `created_at` is another machine's). */
export function sendRetryUntil(req, claimedAt = Date.now()) {
  const seconds = busyRetrySeconds(req)
  return seconds ? claimedAt + seconds * 1000 : 0
}

/** How many seconds of a send's whole wait (`total_wait_seconds`, set by the cross_session tool; null without it)
 *  are left for a reply. Time spent is the request's age on its gateway's clock (`GET /status/<id>`); when the
 *  gateway cannot say, the time since THIS Desktop claimed it plus the pickup estimate (claimDelaySeconds). */
export const replyBudgetOf = (origin, req, claimedAt) => {
  const total = Number(req?.total_wait_seconds)
  if (!(total > 0)) return null
  const waited = claimDelaySeconds(req, claimedAt)
  return async () => {
    const st = await relay(origin, `/status/${enc(req.id)}`, { timeoutMs: 5_000 }).catch(() => null)
    const spent = Number.isFinite(st?.age) ? st.age : waited + (Date.now() - claimedAt) / 1000
    return total - REPLY_MARGIN_S - spent
  }
}

/** How long the request waited on its gateway before this Desktop claimed it, for when `/status` gives no age:
 *  the request's `created_at` (the gateway's clock) against this Desktop's claim time, capped at
 *  MAX_PICKUP_DELAY_S because the two clocks differ; MAX_PICKUP_DELAY_S when the request has no `created_at` or
 *  its `created_at` is more than CLOCK_SLACK_S after the claim (this Mac's clock is behind). */
export function claimDelaySeconds(req, claimedAt = Date.now()) {
  const created = Number(req?.created_at)
  const waited = claimedAt / 1000 - created
  // A created_at clearly after this claim only proves this Mac's clock is behind the gateway's: the request may
  // still have waited the whole pickup window, and assuming none would let the reply wait end after the tool gave
  // up. Up to CLOCK_SLACK_S behind is ordinary drift on a near-instant pickup: count it as none.
  if (!(created > 0) || waited < -CLOCK_SLACK_S) return MAX_PICKUP_DELAY_S
  return Math.max(0, Math.min(MAX_PICKUP_DELAY_S, waited))
}

/** Asks the request's gateway whether its sender still waits (`GET /status/<id>`): true = stop re-submitting.
 *  The sender marks the request cancelled when its wait ends; a request the gateway no longer holds, or one
 *  older than its window on the GATEWAY's clock, is over too. Throws when the gateway cannot be asked. */
export const senderGone = (origin, req) => async () => {
  const st = await relay(origin, `/status/${enc(req.id)}`, { timeoutMs: 8_000 })
  if (st?.state !== 'claimed' || st.cancelled) return true
  return Number.isFinite(st.age) && st.age > busyRetrySeconds(req)
}

async function sessionTitle(target) {
  const meta = await api(target.connectionId, `/api/sessions/${enc(target.sessionId)}${target.profile ? `?profile=${enc(target.profile)}` : ''}`).catch(() => null)
  return meta?.title || ''
}

/** Wait before the next try of a send core refused (never admitted). Resolves null when the try may go, else why
 *  it must not: 'window' (past `retryUntil`, also when a timer fired late: a sleeping Mac, a throttled window),
 *  'disposed' (the plugin instance ended) or 'sender' (`stop()` said the sender gave up). While `stop` cannot
 *  answer, nothing goes. `state.backoff` doubles from OWNER_RETRY_FIRST_MS to OWNER_RETRY_MAX_MS. */
async function nextTry(inst, state, retryUntil, stop) {
  for (;;) {
    const left = retryUntil - Date.now()
    if (left <= 0) return 'window'
    await pause(inst, Math.min(state.backoff, left))
    state.backoff = Math.min(state.backoff * 2, OWNER_RETRY_MAX_MS)
    if (inst.disposed) return 'disposed'
    if (Date.now() > retryUntil) return 'window'
    if (!stop) return null
    let gone
    try {
      gone = await stop()
    } catch {
      continue // the sender cannot be asked right now: submit nothing this round
    }
    if (gone) return 'sender'
    if (inst.disposed || Date.now() > retryUntil) continue // answered late: the checks above end it
    return null
  }
}

/** The note of a `refused` result that ended a retry for `why` (see nextTry) after `tries` tries. */
function refusedNote(why, tries, started) {
  if (why === 'disposed') return 'Nothing was delivered: the Desktop plugin was reloaded or disabled while that chat was busy. Safe to retry.'
  if (why === 'sender') return 'Nothing was delivered: the sender stopped waiting while that chat was busy. Safe to retry.'
  return tries > 1
    ? `Nothing was delivered: another Hermes backend held that chat for the whole retry window (${Math.round((Date.now() - started) / 1000)} s, ${tries} tries). Safe to retry.`
    : 'Nothing was delivered: another Hermes backend holds that chat open. Safe to retry.'
}

/** Deliver `text` as a new user turn into `target`. Optionally wait for the reply. `retryUntil` (epoch ms): keep
 *  re-submitting after core's ownership refusal until then (5 s, doubling to 30 s); without it one refusal is final.
 *  `stop` (async, true = the sender gave up) is asked before every re-submit; when it cannot answer, that round
 *  submits nothing. A disposed plugin instance stops too. Every such end is `refused, retry_safe: true`.
 *  `replyBudget` (async, seconds the sender still waits, asked once the submit is accepted) shortens the reply
 *  wait of a send that spent time reaching a busy chat; the result then carries `reply_wait_seconds`. */
export async function deliver(target, text, waitSeconds = 0, { retryUntil = 0, stop = null, submitTimeoutMs = 60_000, replyBudget = null } = {}) {
  const inst = instance
  // The primary socket already owns open Desktop chats. A pooled profile route may
  // spawn another serve process over the SAME store: resume there is not attachment.
  const primaryConnection = async () => {
    const id = host.state.connectionId?.get?.()
    if (id) return id
    // Null denotes the registry primary, NOT necessarily this device.
    const rows = typeof host.connections === 'function' ? await host.connections() : []
    const primaries = (Array.isArray(rows) ? rows : []).filter(r => r.primary)
    return primaries.length === 1 ? primaries[0].id : null
  }
  const primaryId = await primaryConnection()
  const primaryProfile = host.state.profile?.get?.()
  const primary = typeof host.request === 'function' && primaryId === target.connectionId && primaryProfile === (target.profile || 'default')
  const route = primary ? null : await routeFor(target.connectionId, target.profile)
  if (!primary && !route) throw new Error(`no exact route to ${target.profile || 'default'} on ${target.connectionId}`)
  const request = async (method, params, timeout) => {
    if (primary) {
      if (await primaryConnection() !== primaryId || host.state.profile?.get?.() !== primaryProfile) throw Object.assign(new Error('Gateway changed during delivery; no automatic retry'), { notSent: true })
      return host.request(method, { ...params, profile: target.profile || 'default' }, timeout)
    }
    // A cloud gateway serves every profile from one backend: without `profile` the RPC lands in
    // ITS launch (default) profile — session.resume found nothing in default's state.db and the
    // turn ran there (stray root session). Name the backend profile explicitly, like the primary path.
    return host.requestProfile(route, method, { ...params, profile: route.targetProfile || route.profile || target.profile || 'default' }, timeout)
  }
  const release = !primary && typeof host.retainProfile === 'function' ? await host.retainProfile(route) : null
  try {
    // Nothing was admitted: core refused the turn, or this Desktop never sent it.
    const refused = (live, error, attempts, note, more) => ({ ok: false, delivered: false, status: 'refused', retry_safe: true, live_session_id: live, error, attempts, note, ...more })
    const SWITCHED = 'Nothing was delivered: this Desktop switched gateway or profile before the message was sent. Safe to retry.'
    let resumed
    try {
      resumed = await request('session.resume', { session_id: target.sessionId, omit_messages: true }, 60_000)
    } catch (error) {
      if (error?.notSent) return refused(null, String(error.message), 0, SWITCHED, { not_sent: true })
      throw error
    }
    const live = resumed?.session_id
    if (!live) throw new Error(`could not open session ${target.sessionId} on that gateway`)
    let sub
    let attempts = 0
    const state = { backoff: OWNER_RETRY_FIRST_MS }
    const started = Date.now()
    for (;;) {
      attempts++
      let msg
      try {
        sub = await request('prompt.submit', { session_id: live, text, queued: true }, attempts === 1 ? submitTimeoutMs : OWNER_RETRY_SUBMIT_TIMEOUT_MS)
        break
      } catch (error) {
        msg = String(error?.message || error)
        // The check that guards the primary socket threw before the RPC left this Desktop.
        if (error?.notSent) return refused(live, msg, attempts, SWITCHED, { not_sent: true })
        // The server may have accepted the turn before the socket/response failed.
        // Never try another route or submit again on an uncertain acknowledgement.
        if (!isOwnerRefusal(error)) {
          return { ok: false, delivered: null, status: 'unknown', retry_safe: false, live_session_id: live, error: msg, attempts, note: 'Delivery outcome unknown. Inspect the target transcript; do not resend automatically.' }
        }
      }
      // A lease refusal happens before the turn is admitted: definitely not delivered, so the same submit
      // may go again once the other backend's turn ends. Only an accepted submit ends the outer loop.
      const why = await nextTry(inst, state, retryUntil, stop)
      if (why) return refused(live, msg, attempts, refusedNote(why, attempts, started))
    }
    const out = { ok: ['streaming', 'queued'].includes(sub?.status), delivered: sub?.status === 'streaming', queued: sub?.status === 'queued', status: sub?.status || 'unknown', live_session_id: live, user_row_id: sub?.user_row_id || null, retry_safe: false }
    if (!out.ok) return { ...out, error: `Unexpected submit status: ${out.status}; inspect the target before retrying` }
    if (!waitSeconds) return out
    let wholeWaitEnd = Infinity // when the sender's whole wait ends, less the margin to post the result
    if (replyBudget) {
      const left = Math.max(0, Math.floor(await replyBudget()))
      wholeWaitEnd = Date.now() + (left + REPLY_MARGIN_S) * 1000
      if (left < waitSeconds) {
        out.reply_wait_seconds = waitSeconds = left
        if (!left) return { ...out, reply: null, note: 'Accepted, but reaching the chat used up the whole wait: no time was left to wait for a reply. Read the target later; do not resend.' }
      }
    }

    const after = Number(sub?.user_row_id || 0)
    if (!after) return { ...out, reply: null, note: 'Accepted, but this backend supplied no user row for reply correlation. Inspect the target transcript; do not resend.' }
    const waitStarted = Date.now()
    const deadline = waitStarted + Math.min(600, Math.max(0, waitSeconds)) * 1000
    // Each read gets at most what is left before the whole wait ends: a poll that ran past it would post after
    // the sender gave up.
    const readBudget = () => Math.min(REPLY_POLL_READ_MS, wholeWaitEnd - Date.now())
    let cut = false
    while (Date.now() < deadline) {
      await sleep(Math.max(0, Math.min(REPLY_POLL_PAUSE_MS, wholeWaitEnd - Date.now() - REPLY_POLL_MIN_MS)))
      if (readBudget() < REPLY_POLL_MIN_MS) { cut = true; break }
      const st = await request('session.resume', { session_id: target.sessionId, omit_messages: true }, readBudget()).catch(() => null)
      if (!st || st.running || readBudget() < REPLY_POLL_MIN_MS) continue
      const tr = await readTranscript(target, 200, readBudget()).catch(() => null)
      const messages = [...(tr?.messages || [])].sort((a, b) => Number(a.id) - Number(b.id))
      // Anchor to OUR user row, not the previous turn's reply or a later user's turn.
      const anchor = messages.findIndex(m => m.role === 'user' && Number(m.id) === after)
      if (anchor < 0) continue
      const subsequent = messages.slice(anchor + 1)
      const nextUser = subsequent.findIndex(m => m.role === 'user')
      const replies = (nextUser < 0 ? subsequent : subsequent.slice(0, nextUser)).filter(m => m.role === 'assistant')
      if (replies.length) return { ...out, delivered: true, queued: false, status: 'replied', reply: replies[replies.length - 1].content }
    }
    if (cut) out.reply_wait_seconds = waitSeconds = Math.floor((Date.now() - waitStarted) / 1000)
    return { ...out, reply: null, note: `no correlated reply within ${waitSeconds}s — do not resend automatically` }
  } finally {
    if (typeof release === 'function') release()
  }
}

// ── kanban tasks on every gateway ────────────────────────────────────────────

const TASK_STALE_MS = 60_000
const MAX_TASK_MATCHES = 4 // plain `@query`: tasks share the popover with sessions
const MAX_TASK_SCOPED = 12 // `@task:query`
const LIVE_TASK_STATUSES = new Set(['running', 'ready', 'blocked', 'review', 'triage', 'todo', 'scheduled'])

/** `@task:<board>/<id>` relative to `relativeTo`; `@task:<board>@<gateway>/<id>` elsewhere. */
export function taskRef({ connectionId, board, taskId }, relativeTo, conns) {
  const b = String(board || '').split('@')[0].trim() || 'default'
  if (!connectionId || connectionId === relativeTo) return `@task:${b}/${taskId}`
  const gw = conns.find(c => c.id === connectionId)
  return `@task:${b}@${gw ? gw.key : connectionId}/${taskId}`
}

/** Parse `@task:<board>[@<gateway>]/<id>`, `<gateway>:<id>` or a bare id. Unqualified refs
 *  belong to `origin`; `board` is undefined when the ref doesn't name one. `anyGateway` is set
 *  for a bare id, which may live on any gateway. */
export function parseTaskRef(raw, origin, conns) {
  const unfence = s => s.trim().replace(/^[`"']|[`"']$/g, '').trim()
  const text = unfence(unfence(String(raw || '')).replace(/^@task:/, ''))
  if (!text) return { error: 'empty task reference' }
  let gateway = null
  let board
  let taskId
  const slash = text.lastIndexOf('/')
  if (slash !== -1) {
    let head = text.slice(0, slash)
    taskId = text.slice(slash + 1).trim()
    const at = head.indexOf('@')
    if (at !== -1) {
      gateway = head.slice(head.lastIndexOf('@') + 1)
      head = head.slice(0, at)
    }
    board = head || undefined
  } else {
    const colon = text.indexOf(':')
    if (colon !== -1) {
      gateway = text.slice(0, colon)
      taskId = text.slice(colon + 1).trim()
    } else {
      taskId = text
    }
  }
  if (!taskId) return { error: `no task id in "${raw}"` }
  if (!/^t_[0-9a-z]+$/i.test(taskId)) return { error: `"${taskId}" is not a kanban task id (t_…)` }
  let connectionId = origin
  if (gateway) {
    const gw = findGateway(conns, gateway)
    if (!gw) return { error: `unknown gateway "${gateway}" — connected: ${conns.map(c => c.key).join(', ')}` }
    connectionId = gw.id
  }
  return { connectionId, board, taskId, anyGateway: !gateway && !board }
}

const taskActivity = t => Number(t.completed_at || t.started_at || t.created_at || 0)

/** Slim board rows to what typeahead/list need (a busy board is ~1 MB). */
export function slimTasks(board, columns, conn) {
  const out = []
  for (const col of Array.isArray(columns) ? columns : []) {
    for (const t of Array.isArray(col?.tasks) ? col.tasks : []) {
      if (!t?.id || t.status === 'archived') continue
      out.push({
        id: t.id,
        title: t.title || '',
        status: t.status || col.name || '',
        assignee: t.assignee || '',
        priority: t.priority || 0,
        created_at: t.created_at || 0,
        started_at: t.started_at || 0,
        completed_at: t.completed_at || 0,
        board,
        _conn: conn.id,
        _gwLabel: conn.label,
        _gwKey: conn.key || conn.id
      })
    }
  }
  return out
}

const taskCache = new Map() // connectionId -> {at, rows}
const taskInflight = new Map()
const taskErrors = new Map()

function fetchTasks(conn, force = false) {
  const cached = taskCache.get(conn.id)
  if (!force && cached && Date.now() - cached.at < TASK_STALE_MS) return Promise.resolve(cached.rows)
  if (taskInflight.has(conn.id)) return taskInflight.get(conn.id)
  const p = (async () => {
    const res = await api(conn.id, '/api/plugins/kanban/boards', { timeoutMs: 15_000 })
    const boards = (Array.isArray(res?.boards) ? res.boards : []).filter(b => b?.slug && (b.total == null || b.total > 0))
    const lists = await Promise.all(
      boards.map(b =>
        api(conn.id, `/api/plugins/kanban/board?board=${enc(b.slug)}`, { timeoutMs: 20_000 })
          .then(board => slimTasks(b.slug, board?.columns, conn))
          .catch(() => [])
      )
    )
    return lists.flat()
  })()
    .then(rows => {
      taskCache.set(conn.id, { at: Date.now(), rows })
      taskErrors.delete(conn.id)
      notifyChanged()
      scheduleWarmSave()
      return rows
    })
    .catch(error => {
      taskErrors.set(conn.id, String(error?.message || error).slice(0, 300))
      const old = taskCache.get(conn.id)
      taskCache.set(conn.id, { at: Date.now() - TASK_STALE_MS + 15_000, rows: old?.rows || [] })
      notifyChanged()
      return old?.rows || []
    })
    .finally(() => taskInflight.delete(conn.id))
  taskInflight.set(conn.id, p)
  notifyChanged()
  return p
}

async function allTasks(force = false) {
  const conns = await connections(force, true)
  return fetchTasks(primaryGateway(conns), force)
}

function cachedTasks() {
  const out = []
  for (const { rows } of taskCache.values()) out.push(...rows)
  return out
}

function refreshStaleTasks() {
  void connections(false, true).then(conns => void fetchTasks(primaryGateway(conns)))
}

/** Title-first match score for a task row; `loose` also matches assignee, board, status, gateway. */
export function taskScore(row, query, { loose = false } = {}) {
  const q = String(query || '').trim()
  if (/^t_[0-9a-f]*$/i.test(q)) return String(row.id).toLowerCase().startsWith(q.toLowerCase()) ? 10 : 0
  return score({ title: row.title, preview: loose ? `${row.assignee} ${row.board} ${row.status}` : '', _gwLabel: loose ? row._gwLabel : '', id: row.id }, q)
}

export function taskItems(rows, rawQuery, { active = 'local', conns = [], now = Date.now(), status = null } = {}) {
  const query = String(rawQuery || '')
  const lower = query.toLowerCase()
  const items = []
  if (lower.length >= 2 && 'task'.startsWith(lower)) {
    items.push({ insert: '@task:', display: '@task:', meta: 'Mention a kanban task (any gateway)', icon: 'simple' })
  }
  const scoped = lower.startsWith('task:')
  const q = (scoped ? query.slice('task:'.length) : query).trim()
  const idQuery = /^t_[0-9a-f]*$/i.test(q)
  if (!scoped && !idQuery && q.length < 3) return items

  const live = t => (LIVE_TASK_STATUSES.has(t.status) ? 1 : 0)
  const recency = (a, b) => live(b) - live(a) || taskActivity(b) - taskActivity(a)
  const picked = !q
    ? [...rows].sort(recency).slice(0, MAX_TASK_SCOPED)
    : rows
        .map(row => ({ row, s: taskScore(row, q, { loose: scoped }) }))
        .filter(x => x.s > 0)
        .sort((a, b) => b.s - a.s || recency(a.row, b.row))
        .slice(0, scoped || idQuery ? MAX_TASK_SCOPED : MAX_TASK_MATCHES)
        .map(x => x.row)

  const multi = new Set(rows.map(r => r._conn)).size > 1 || conns.length > 1
  for (const row of picked) {
    const bits = [`Task · ${row.status}`]
    if (multi) bits.push(row._conn === active ? `${row._gwLabel} (this gateway)` : row._gwLabel)
    if (row.board && row.board !== 'default') bits.push(`board ${row.board}`)
    if (row.assignee) bits.push(`@${row.assignee}`)
    bits.push(ago(taskActivity(row), now))
    items.push({
      insert: taskRef({ connectionId: row._conn, board: row.board, taskId: row.id }, active, conns),
      display: `${row.title || '(untitled)'} · ${row.id}`,
      meta: bits.filter(Boolean).join(' · '),
      icon: 'simple'
    })
  }
  items.push(...statusItems(status, 'tasks', '@task:'))
  return items
}

const clip = (s, n) => {
  const t = String(s ?? '')
  return t.length > n ? `${t.slice(0, n)}…[truncated]` : t
}

/** GET a task on its gateway: the named board first, then every other board there. */
async function fetchTask(connectionId, taskId, board) {
  const is404 = e => /\b404\b|not found/i.test(String(e?.message || e))
  const one = b => api(connectionId, `/api/plugins/kanban/tasks/${enc(taskId)}${b ? `?board=${enc(b)}` : ''}`, { timeoutMs: 15_000 })
  const tried = new Set()
  for (const b of [board, undefined]) {
    if (tried.has(b || '')) continue
    tried.add(b || '')
    try {
      return { data: await one(b), board: b || '' }
    } catch (e) {
      if (!is404(e)) throw e
    }
  }
  // A failed board listing means the other boards were never searched: that is "unknown", not "missing".
  const res = await api(connectionId, '/api/plugins/kanban/boards', { timeoutMs: 15_000 }).catch(e => {
    throw new Error(`board list unavailable after a miss on ${board || 'default'}: ${e?.message || e}`)
  })
  for (const b of (res?.boards || []).map(x => x?.slug).filter(Boolean)) {
    if (tried.has(b)) continue
    try {
      return { data: await one(b), board: b }
    } catch (e) {
      if (!is404(e)) throw e
    }
  }
  return null
}

export function summarizeTask(data, limit = 10) {
  const t = data?.task || {}
  // Resolve custody before dropping event payloads/truncating history. An explicit empty
  // receipt is authoritative; never borrow one from an older completion or the home gateway.
  const completion = (data?.events || []).findLast(e => e.kind === 'completed')
  const receipt = data?.artifact_receipt ?? completion?.payload?.artifact_receipt
  return {
    artifact_receipt: Array.isArray(receipt) ? receipt : [],
    id: t.id,
    title: t.title,
    status: t.status,
    // Where this answer came from: "replica" = the gateway's Board replica copy of a card another gateway
    // (owner, its created_on) created and owns; "live" = the gateway's own file. Writes on a replica copy
    // are refused with foreign_card naming the owner.
    ...(data?.source ? { source: data.source } : {}),
    ...(data?.wait_observation ? { wait_observation: data.wait_observation } : {}),
    ...(data?.owner ? { owner: data.owner } : {}),
    // A ready card's place in the queue that starts it (lane local: ahead/running/limit; lane
    // worker_pool: the Board's last reason), so a long wait reads as queued, not stuck.
    ...(data?.queue ? { queue: data.queue } : {}),
    ...(data?.queue_note ? { queue_note: data.queue_note } : {}),
    assignee: t.assignee || null,
    priority: t.priority,
    created_by: t.created_by || null,
    created_at: t.created_at ? new Date(t.created_at * 1000).toISOString() : null,
    started_at: t.started_at ? new Date(t.started_at * 1000).toISOString() : null,
    completed_at: t.completed_at ? new Date(t.completed_at * 1000).toISOString() : null,
    block_kind: t.block_kind || null,
    last_failure_error: t.last_failure_error ? clip(t.last_failure_error, 1500) : null,
    session_id: t.session_id || null,
    workspace: t.workspace_path || null,
    body: clip(t.body, 6000),
    latest_summary: clip(t.latest_summary || t.result, 4000),
    parents: data?.links?.parents || [],
    children: data?.links?.children || [],
    link_tasks: (data?.link_tasks || []).map(x => ({ id: x.id, title: x.title, status: x.status })),
    runs: (data?.runs || []).slice(-5).map(r => ({ id: r.id, profile: r.profile, outcome: r.outcome || r.status, summary: clip(r.summary || r.error, 800) })),
    comments: (data?.comments || []).slice(-limit).map(c => ({ author: c.author, at: c.created_at ? new Date(c.created_at * 1000).toISOString() : null, body: clip(c.body, 2000) })),
    events: (data?.events || []).filter(e => e.kind !== 'heartbeat').slice(-limit).map(e => ({ kind: e.kind, at: e.created_at ? new Date(e.created_at * 1000).toISOString() : null }))
  }
}

/** The owner-naming message from a gateway's 409 ``foreign_card`` refusal (the bridge throws
 *  `409: {"detail":"foreign_card: <message>"}`), or null for any other error. */
export function foreignCardRefusal(e) {
  const text = String(e?.message || e || '')
  if (!text.includes('foreign_card:')) return null
  let detail = text
  try {
    const body = JSON.parse(text.slice(text.indexOf('{')))
    detail = String(body?.detail ?? body?.error ?? text)
  } catch {
    /* not a JSON body: use the text after the marker */
  }
  return detail.slice(detail.indexOf('foreign_card:') + 'foreign_card:'.length).trim() || null
}

/** Resolve a task ref to {target, found:{data, board}}; a bare id is searched on every gateway
 *  (origin first). */
async function resolveTask(rawTarget, origin, conns) {
  const target = parseTaskRef(rawTarget, origin, conns)
  if (target.error) return { error: target.error }
  const order = target.anyGateway ? [origin, ...conns.map(c => c.id).filter(id => id !== origin)] : [target.connectionId]
  const gwName = id => conns.find(c => c.id === id)?.key || id
  // A gateway that answered with an error (503 gateway_not_ready while it drains for a restart, a
  // timeout) was never searched. Reporting that as "not found" made agents conclude a live card was
  // deleted, so name the failure and say it is retryable.
  const unreachable = []
  // A synced gateway answers a card another gateway owns from its Board replica (source "replica"). Keep
  // looking for the gateway that holds it live (its comments land there); use the replica copy only when no
  // reachable gateway does, e.g. a card a Board worker node created, which no Desktop reaches.
  let replica = null
  for (const connectionId of order) {
    let found = null
    try {
      found = await fetchTask(connectionId, target.taskId, target.board)
    } catch (e) {
      unreachable.push(`${gwName(connectionId)}: ${clip(e?.message || e, 300)}`)
      continue
    }
    if (!found) continue
    const hit = { target: { ...target, connectionId, board: found.board || target.board }, found }
    if (found.data?.source !== 'replica' || !target.anyGateway) return hit
    replica ||= hit
  }
  if (replica) {
    return unreachable.length
      ? { ...replica, note: `read from ${gwName(replica.target.connectionId)}'s replica copy; lookup failed on ${unreachable.join('; ')}` }
      : replica
  }
  if (unreachable.length) {
    return { error: `could not read task ${target.taskId}: lookup failed on ${unreachable.join('; ')}. ` +
      'This does not mean the task is missing; the gateway was unavailable (e.g. draining for a restart). Retry in a few minutes.',
    retryable: true }
  }
  return { error: `task ${target.taskId} not found${target.anyGateway ? ' on any connected gateway' : ` on ${gwName(target.connectionId)}`}` }
}

async function performTaskRequest(req, origin, conns) {
  const args = req?.args || {}
  const action = req.action

  if (action === 'task_list') {
    let rows = await allTasks(true)
    if (args.gateway) {
      const gw = findGateway(conns, args.gateway)
      if (!gw) return { ok: false, error: `unknown gateway "${args.gateway}" — connected: ${conns.map(c => c.key).join(', ')}` }
      rows = rows.filter(r => r._conn === gw.id)
    }
    if (args.status) {
      const want = new Set(String(args.status).toLowerCase().split(/[\s,|]+/).filter(Boolean))
      rows = rows.filter(r => want.has(String(r.status).toLowerCase()))
    }
    const limit = Math.max(1, Math.min(100, Number(args.limit) || 20))
    const recency = (a, b) => taskActivity(b) - taskActivity(a)
    const picked = args.query
      ? rows.map(r => ({ r, s: taskScore(r, args.query, { loose: true }) })).filter(x => x.s > 0).sort((a, b) => b.s - a.s || recency(a.r, b.r)).map(x => x.r)
      : [...rows].sort(recency)
    return {
      ok: true,
      gateways: conns.map(c => ({ name: c.key, label: c.label, id: c.id, this_gateway: c.id === origin, ...(taskErrors.has(c.id) ? { error: taskErrors.get(c.id) } : {}) })),
      tasks: picked.slice(0, limit).map(r => ({
        ref: taskRef({ connectionId: r._conn, board: r.board, taskId: r.id }, origin, conns),
        id: r.id,
        title: r.title,
        status: r.status,
        assignee: r.assignee || null,
        gateway: r._gwKey,
        board: r.board,
        last_activity: taskActivity(r) ? new Date(taskActivity(r) * 1000).toISOString() : null
      }))
    }
  }

  const { target, found, error, retryable, note } = await resolveTask(args.target, origin, conns)
  if (error) return { ok: false, error, ...(retryable ? { retryable: true } : {}) }
  const gw = conns.find(c => c.id === target.connectionId)
  const ref = taskRef(target, origin, conns)

  if (action === 'task_read') {
    return { ok: true, gateway: gw?.key || target.connectionId, board: target.board || 'default', ref, task: summarizeTask(found.data, Number(args.limit) || 10), ...(note ? { note } : {}) }
  }

  if (action === 'task_comment') {
    const body = String(args.message || '').trim()
    if (!body) return { ok: false, error: 'message is required for comment' }
    const sender = req.sender || {}
    const author = String(sender.title || sender.session_id || 'cross-gateway agent').slice(0, 80)
    // An agent wrote this (cross_task), not a person in the GUI: say so, or the endpoint records it as
    // human and the worker reads it as the operator's words. Set here, never from args. Cores that
    // predate the field ignore it (and keep recording human).
    const writerSession = String(sender.session_id || '').slice(0, 200)
    const post = { body, author, writer_kind: 'agent', ...(writerSession ? { writer_session: writerSession } : {}) }
    // kanban-d1b921f32e: the origin gateway verified this comment carries the user's reply (cross_task
    // relays_user_message). Pass it on only for the sending session; the receiving core stores it as sent
    // (cores that predate the field ignore it).
    const relay = args.relayed_human
    if (relay && typeof relay === 'object' && writerSession && String(relay.session || '') === writerSession &&
        Number.isInteger(Number(relay.message_id)) && Number.isFinite(Number(relay.at))) {
      post.relayed_human = { session: writerSession, message_id: Number(relay.message_id), at: Math.trunc(Number(relay.at)) }
    }
    try {
      await api(target.connectionId, `/api/plugins/kanban/tasks/${enc(target.taskId)}/comments${target.board ? `?board=${enc(target.board)}` : ''}`, {
        method: 'POST',
        body: post,
        timeoutMs: 15_000
      })
    } catch (e) {
      // 409 foreign_card: the gateway has only a replica copy; its message names the owner. Pass it on
      // verbatim so the agent never reads it as "not found".
      const refusal = foreignCardRefusal(e)
      if (refusal) return { ok: false, rejection: 'foreign_card', error: refusal, gateway: gw?.key || target.connectionId, ref }
      throw e
    }
    taskCache.delete(target.connectionId)
    return { ok: true, commented: true, gateway: gw?.key || target.connectionId, ref }
  }

  return { ok: false, error: `unknown action ${action}${stampNote()}` }
}

// ── typeahead ────────────────────────────────────────────────────────────────

function focusedIds() {
  const ids = new Set()
  for (const key of ['focusedStoredSessionId', 'focusedSessionId', 'activeSessionId']) {
    try {
      const v = host.state[key]?.get?.()
      if (v) ids.add(String(v))
    } catch {
      /* optional */
    }
  }
  return ids
}

/** Popover rows saying a gateway is still loading (nothing cached yet) or failed. Picking one
 *  inserts the bare scoped prefix, like the `@session:` helper row. */
export function statusItems(status, kind, prefix) {
  const items = []
  if (status?.loading?.length) {
    items.push({ insert: prefix, display: `Loading ${kind} from ${status.loading.join(', ')}…`, meta: 'This list updates when they arrive', icon: kind === 'tasks' ? 'simple' : 'session' })
  }
  for (const { label, error } of status?.failed || []) {
    items.push({ insert: prefix, display: `Couldn't load ${kind} from ${label}`, meta: String(error || 'unknown error').slice(0, 160), icon: kind === 'tasks' ? 'simple' : 'session' })
  }
  return items
}

/** The `limit` best rows by score (ties: `tiebreak`), without sorting every match: a short query
 *  can match thousands of rows and this runs per keystroke. Exported for tests. */
export function topMatches(rows, scoreOf, tiebreak, limit) {
  const top = [] // ascending by rank: top[0] is the weakest kept
  const worse = (a, b) => a.s < b.s || (a.s === b.s && tiebreak(a.row, b.row) > 0)
  for (const row of rows) {
    const s = scoreOf(row)
    if (s <= 0) continue
    const hit = { row, s }
    if (top.length === limit && !worse(top[0], hit)) continue
    if (top.length === limit) top.shift()
    let i = 0
    while (i < top.length && worse(top[i], hit)) i++
    top.splice(i, 0, hit)
  }
  return top.reverse().map(x => x.row)
}

export function sessionItems(rows, rawQuery, { active = 'local', conns = [], exclude = new Set(), now = Date.now(), status = null } = {}) {
  const query = String(rawQuery || '')
  const lower = query.toLowerCase()
  const items = []

  if (lower.length >= 2 && 'session'.startsWith(lower)) {
    items.push({ insert: '@session:', display: '@session:', meta: 'Mention a session (any gateway)', icon: 'session' })
  }

  const scoped = lower.startsWith('session:')
  const q = scoped ? query.slice('session:'.length) : query
  if (!scoped && q.length < 2) return items

  const multi = conns.length > 1 || rows.some(r => r._conn !== rows[0]._conn)
  const keep = r => r && r.id && !(r._conn === active && exclude.has(r.id))
  const recency = (a, b) => Number(b.last_active || b.started_at || 0) - Number(a.last_active || a.started_at || 0)

  const opts = { noPreview: /\s/.test(q.trim()) }
  const picked = !q.trim()
    ? rows.filter(keep).sort(recency).slice(0, MAX_RECENT)
    : // A multi-word query is a name being typed across spaces (`@baby bear`): its words must hit
      // the title/gateway/id, not the preview, or ordinary prose after `@name ` would keep matching
      // some transcript and hold the popover (and Enter) open.
      topMatches(rows, row => (keep(row) ? score(row, q, opts) : 0), recency, MAX_MATCHES)

  for (const row of picked) {
    const bits = ['Session']
    if (multi) bits.push(row._conn === active ? `${row._gwLabel} (this gateway)` : row._gwLabel)
    bits.push(ago(row.last_active || row.started_at, now))
    if (row.message_count) bits.push(`${row.message_count} msgs`)
    items.push({
      insert: sessionRef({ connectionId: row._conn, profile: row.profile, sessionId: row.id }, active, conns),
      display: rowLabel(row),
      meta: bits.filter(Boolean).join(' · '),
      icon: 'session'
    })
  }
  items.push(...statusItems(status, 'sessions', '@session:'))
  return items
}

// ── doubled-prefix repair ────────────────────────────────────────────────────

const DOUBLED_RE = /@session:([`"']?)@session:([^\s`"']+)\1/g

export function fixDraftText(text) {
  return typeof text === 'string' ? text.replace(DOUBLED_RE, '@session:$2') : text
}

export function fixChip(chip) {
  const id = chip?.dataset?.refId || ''
  if (chip?.dataset?.refKind !== 'session' || !id.startsWith('@session:')) return false
  const value = id.slice('@session:'.length)
  chip.dataset.refId = value
  chip.dataset.refText = `@session:${value}`
  chip.title = value
  return true
}

function fixAllChips(root = document) {
  for (const chip of root.querySelectorAll?.('span.ref[data-ref-kind="session"]') || []) fixChip(chip)
}

// ── /tell ────────────────────────────────────────────────────────────────────

export const TELL_RE = /^\s*\/tell\s+(@session:(?:`[^`]+`|"[^"]+"|'[^']+'|\S+))\s+([\s\S]*\S[\s\S]*)$/

async function handleTell(text) {
  const m = TELL_RE.exec(text)
  if (!m) return false
  const conns = await connections()
  const target = parseRef(m[1], activeConnectionId(conns), conns)
  if (target.error) {
    host.notifyError?.(new Error(target.error), 'Could not send')
    return 'error'
  }
  if (!target.profile) target.profile = 'default'
  try {
    const title = await sessionTitle(target)
    const result = await deliver(target, m[2].trim(), 0)
    if (!result.ok) throw new Error(`${result.error || 'Send not acknowledged'}. ${result.note || 'Inspect the target before retrying.'}`)
    const gw = conns.find(c => c.id === target.connectionId)
    host.notify?.({ kind: 'success', title: result.queued ? 'Message queued' : 'Message sent', message: `→ "${title || target.sessionId}" on ${gw?.label || target.connectionId}` })
    return 'sent'
  } catch (error) {
    host.notifyError?.(error instanceof Error ? error : new Error(String(error)), 'Could not send')
    return 'error'
  }
}

// ── courier for the cross_session agent tool ─────────────────────────────────

const courierState = new Map() // connectionId -> {until}
// Per connection, not one flag for the whole tick: a stalled backend (this Mac's own gateway under
// load, 10 s timeouts) must not hold back the drain of every other gateway, whose liveness window is 20 s.
const courierInflight = new Set()
const drainAgain = new Set() // connectionId: a push arrived while its drain was in flight; run once more after it
const pingInflight = new Set()
const feedConns = new Map() // gateway outbox feed id -> Set of connectionIds (learned from /outbox and /ping replies)
const connFeed = new Map() // connectionId -> the feed its own /outbox or /ping reply named
const pushAt = new Map() // connectionId -> when its last push or heartbeat arrived
const lastDrainAt = new Map() // connectionId -> last successful drain
const lastPingAt = new Map() // connectionId -> last successful drain or courier ping (both refresh liveness)
export const RESULT_RETRY_MS = [1_000, 3_000, 5_000, null]

export async function performRequest(req, origin, conns) {
  const claimedAt = Date.now() // this Desktop's clock: the busy-retry window of a send starts here
  const args = req?.args || {}
  const action = req?.action

  if (String(action || '').startsWith('task_')) return performTaskRequest(req, origin, conns)
  if (action === 'user_terminal') return performUserTerminal(req, origin, conns)

  if (action === 'list') {
    let rows = await allRows(true)
    if (args.gateway) {
      const gw = findGateway(conns, args.gateway)
      if (!gw) return { ok: false, error: `unknown gateway "${args.gateway}" — connected: ${conns.map(c => c.key).join(', ')}` }
      rows = rows.filter(r => r._conn === gw.id)
    }
    const limit = Math.max(1, Math.min(100, Number(args.limit) || 20))
    const recency = (a, b) => Number(b.last_active || 0) - Number(a.last_active || 0)
    const picked = args.query
      ? rows.map(r => ({ r, s: score(r, args.query) })).filter(x => x.s > 0).sort((a, b) => b.s - a.s || recency(a.r, b.r)).map(x => x.r)
      : [...rows].sort(recency)
    return {
      ok: true,
      gateways: conns.map(c => ({ name: c.key, label: c.label, id: c.id, this_gateway: c.id === origin, ...(rowErrors.has(c.id) ? { error: rowErrors.get(c.id) } : {}) })),
      sessions: picked.slice(0, limit).map(r => ({
        ref: sessionRef({ connectionId: r._conn, profile: r.profile, sessionId: r.id }, origin, conns),
        title: rowLabel(r),
        gateway: r._gwKey,
        profile: r.profile || 'default',
        last_active: r.last_active ? new Date(r.last_active * 1000).toISOString() : null,
        message_count: r.message_count || 0
      }))
    }
  }

  const target = parseRef(args.target, origin, conns)
  if (target.error) return { ok: false, error: target.error }
  if (!target.profile) target.profile = 'default'
  const gw = conns.find(c => c.id === target.connectionId)

  if (action === 'authority_read') {
    const tr = await readAuthorityTranscript(target)
    return { gateway: gw?.key || target.connectionId, ref: sessionRef(target, origin, conns), ...tr }
  }

  if (action === 'read') {
    const tr = await readTranscript(target, Number(args.limit) || 40)
    return { ok: true, gateway: gw?.key || target.connectionId, ref: sessionRef(target, origin, conns), ...tr }
  }

  if (action === 'send') {
    let text = String(args.message || '')
    if (!req.prewrapped) {
      const sender = req.sender || {}
      const senderRef = sender.session_id
        ? sessionRef({ connectionId: origin, profile: sender.profile, sessionId: sender.session_id }, target.connectionId, conns)
        : ''
      const header = `[Message from another Hermes session${sender.title ? ` "${sender.title}"` : ''}${senderRef ? ` (${senderRef})` : ''}]`
      text = `${header}\n\n${text}`
    }
    const wait = Number(req.wait_for_reply) || 0
    // A gateway that runs its own Desktop holds its open chats on that Desktop's backend; this
    // Desktop only reaches it through a separate serve process, which core refuses ("This chat
    // is open in another Hermes window"). Hand the send to that gateway's own courier.
    const home = conns.find(c => c.kind === 'local')
    const viaForward = !req.forwarded && target.connectionId !== (home?.id || 'local')
    const retryUntil = sendRetryUntil(req, claimedAt)
    const stop = senderGone(origin, req)
    const replyBudget = replyBudgetOf(origin, req, claimedAt)
    let res
    if (!viaForward) {
      res = await deliver(target, text, wait, { retryUntil, stop, replyBudget })
    } else {
      // Each round asks the target gateway's own courier first, then this Desktop's direct route. A round only
      // moves on from a route that answered `refused` (never admitted) or took nothing (forwardSend null), and
      // any other answer ends the send, so at most one submit is ever accepted.
      const inst = instance
      const state = { backoff: OWNER_RETRY_FIRST_MS }
      for (let round = 1; ; round++) {
        // A forward round can take FORWARD_ROUND_MS; late in the window only the direct route still answers in time.
        const forward = round === 1 || retryUntil - Date.now() >= FORWARD_ROUND_MS - OWNER_RETRY_SUBMIT_TIMEOUT_MS
        // forwardSend sizes the far courier's wait from what is left when its request goes out (replyBudget).
        let forwarded = forward ? await forwardSend(target, text, wait, replyBudget) : null
        // Refused there = never admitted, and the chat may be open in THIS Desktop (its backend on
        // that gateway owns it): the direct route is then the owning one.
        if (forwarded?.status === 'refused') {
          if (round > 1 && Date.now() > retryUntil) {
            res = { ...forwarded, attempts: round, note: refusedNote('window', round, claimedAt) }
            break
          }
          forwarded = null
        }
        res = forwarded || (await deliver(target, text, wait, { submitTimeoutMs: round === 1 ? 60_000 : OWNER_RETRY_SUBMIT_TIMEOUT_MS, replyBudget }))
        if (res.status !== 'refused' || !res.retry_safe || res.not_sent) break
        const why = await nextTry(inst, state, retryUntil, stop)
        if (why) {
          res = { ...res, attempts: round, note: refusedNote(why, round, claimedAt) }
          break
        }
      }
    }
    return { ...res, gateway: gw?.key || target.connectionId, ref: sessionRef(target, origin, conns) }
  }

  return { ok: false, error: `unknown action ${action}${stampNote()}` }
}

// ── run_in_user_terminal relayed from a gateway with no screen ───────────────
// The remote tool addresses the request to this Mac (route = its device name), so only this courier
// claims it. The job runs on THIS Mac's own backend (user-terminal plugin routes), which opens the
// confirm window; nothing runs until the owner types y there.

// Surfaces whose user is the owner. The remote tool already refuses the rest; this is the second gate.
const OWNER_SURFACES = new Set(['desktop', 'api_server', 'tui', 'cli', 'local'])
const UT_BASE = '/api/plugins/user-terminal'

export function ownerSurface(platform) {
  const ids = String(platform || '')
    .split(',')
    .map(s => s.trim().toLowerCase())
    .filter(Boolean)
  return ids.length > 0 && ids.every(id => OWNER_SURFACES.has(id))
}

// Desktop mints a fresh gateway ticket over the control socket before each REST call to its own
// backend (core local-gateway.ts mintLocalGatewayTicket). These errors all come from that step,
// so the request itself was never sent: retrying cannot run a command twice. A loaded Mac stalls
// that socket for a few seconds at a time (10-30: load 105 on 16 cores, 773 such errors).
export const PRE_SEND_RE = /Gateway ticket (bootstrap failed|control socket missing|connection closed|deadline)|Invalid gateway ticket|fresh private ticket/i
export const PRE_SEND_RETRY_MS = [1_000, 2_000, 3_000, 4_000, 5_000, 5_000]

const PRE_SEND_BUDGET_MS = 25_000 // inside the gateway's wait for the answer (START_RESULT_S 60, status POLL_S+30)

export async function apiPreSendRetry(connectionId, path, opts, delays = PRE_SEND_RETRY_MS) {
  const started = Date.now()
  for (let attempt = 0; ; attempt++) {
    try {
      return await api(connectionId, path, opts)
    } catch (error) {
      if (attempt >= delays.length || Date.now() - started > PRE_SEND_BUDGET_MS) throw error
      if (!PRE_SEND_RE.test(String(error?.message || error))) throw error
      await sleep(delays[attempt])
    }
  }
}

export async function performUserTerminal(req, origin, conns) {
  const home = conns.find(isHome)
  if (!home) return { ok: false, error: 'this Desktop has no local backend to open a terminal on' }
  const sender = req?.sender || {}
  if (!ownerSurface(sender.platform)) {
    return { ok: false, error: `refused: the request came from a ${sender.platform || 'unknown'} session, not the owner's own chat. Ask the owner to request it from their Hermes chat.` }
  }
  const args = req?.args || {}
  // Named by THIS Desktop (the connection it drained), never by the remote agent.
  const gw = conns.find(c => c.id === origin)
  const gateway = gw?.key || origin
  const device = conns.find(isHome)?.device || home.key
  try {
    if (args.withdraw_request) {
      // Withdrawal of a request this courier (or an earlier Desktop) claimed from that gateway. Sent on /start
      // with origin.withdraw so a backend whose routes were mounted earlier serves it; a Mac module from before
      // relayed withdrawal refuses the empty command and opens nothing.
      const res = await apiPreSendRetry(home.id, `${UT_BASE}/start`, {
        method: 'POST',
        body: {
          command: '',
          reason: '',
          cwd: '',
          origin: { gateway, request_id: String(args.withdraw_request || ''), job_id: String(args.withdraw_job || ''), withdraw: String(args.reason || 'withdrawn by its gateway') }
        },
        timeoutMs: 40_000
      })
      return { ...res, device }
    }
    if (args.focus && args.job_id) {
      // action=focus: raise the job's window. Sent on /start with origin.focus (like withdraw) so a backend whose
      // routes were mounted earlier serves it; a Mac module from before focus refuses the empty command.
      const res = await apiPreSendRetry(home.id, `${UT_BASE}/start`, {
        method: 'POST',
        body: { command: '', reason: '', cwd: '', origin: { gateway, job_id: String(args.job_id), focus: true } },
        timeoutMs: 40_000
      })
      return { ...res, device }
    }
    if (args.enter && args.job_id) {
      // action=enter (agent-7e5ac22ea5): press Return once in the job's window, after the user confirmed the step in
      // chat. Same /start route as focus; a Mac module from before enter refuses the empty command (nothing pressed).
      const res = await apiPreSendRetry(home.id, `${UT_BASE}/start`, {
        method: 'POST',
        body: { command: '', reason: '', cwd: '', origin: { gateway, job_id: String(args.job_id), enter: true } },
        timeoutMs: 40_000
      })
      return { ...res, device }
    }
    if (args.job_id) {
      const wait = Math.max(0, Math.min(25, Number(args.wait_s) || 0))
      const res = await apiPreSendRetry(home.id, `${UT_BASE}/status/${enc(args.job_id)}?gateway=${enc(gateway)}&wait_s=${wait}`, { timeoutMs: (wait + 20) * 1000 })
      return { ...res, device }
    }
    const res = await apiPreSendRetry(home.id, `${UT_BASE}/start`, {
      method: 'POST',
      body: {
        command: String(args.command || ''),
        reason: String(args.reason || ''),
        cwd: String(args.cwd || ''),
        // request_id: the gateway's own request id, so it can find this job again if it lost the job_id.
        origin: { gateway, gateway_label: gw?.label || '', profile: sender.profile || 'default', session_id: sender.session_id || '', title: sender.title || '', request_id: String(req?.id || '') }
      },
      timeoutMs: 40_000
    })
    return { ...res, device }
  } catch (error) {
    const msg = String(error?.message || error)
    const hint = /404|not found/i.test(msg) ? ' (this Mac\'s backend has no user-terminal routes: enable the user-terminal plugin and update it)' : ''
    return { ok: false, error: `could not reach the user-terminal plugin on ${device}: ${msg}${hint}`, device }
  }
}

const relay = (connectionId, path, opts) => api(connectionId, `/api/plugins/${PLUGIN_ID}${path}`, opts)

/** Hand a send to the target gateway's own Desktop courier. Returns null when that gateway has
 *  no live home courier (or predates forwarding) and nothing was queued there, so the caller
 *  delivers directly. Never returns null once the forwarded request may have been claimed. */
export async function forwardSend(target, text, waitSeconds = 0, replyBudget = null) {
  const ping = await relay(target.connectionId, '/ping', { timeoutMs: 8_000 }).catch(() => null)
  if (!ping?.forwarding || !ping?.home_courier) return null
  const id = `fwd-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
  // With a sender's budget, the far courier gets what is left of it NOW, less this side's next poll, as its own
  // whole wait: it counts its pickup and submit against that on its gateway's clock and posts by then. Its reply
  // wait is capped too, for a far courier from before total_wait_seconds.
  let budgetEnd = Infinity
  let farWait = waitSeconds
  let farTotal = null
  if (replyBudget && waitSeconds) {
    const left = await replyBudget()
    budgetEnd = Date.now() + Math.max(0, left) * 1000
    farTotal = Math.max(0, Math.floor(left - FORWARD_ENQUEUE_TIMEOUT_S - FORWARD_RESULT_MARGIN_S))
    farWait = Math.max(0, Math.min(waitSeconds, farTotal - REPLY_MARGIN_S))
  }
  const request = {
    id,
    action: 'send',
    args: { target: `@session:${target.profile || 'default'}/${target.sessionId}`, message: text },
    prewrapped: true,
    forwarded: true,
    wait_for_reply: farWait,
    ...(farTotal ? { total_wait_seconds: farTotal } : {}),
    ttl: 600
  }
  const shortened = res => (res?.ok && farWait < waitSeconds
    ? { ...res, reply_wait_seconds: Math.min(farWait, Number(res.reply_wait_seconds ?? farWait)) }
    : res)
  const status = () => relay(target.connectionId, `/status/${id}`, { timeoutMs: 10_000 }).catch(() => null)
  const withdraw = async () => !!(await relay(target.connectionId, '/cancel', { method: 'POST', body: { id }, timeoutMs: 10_000 }).catch(() => null))?.ok
  const unknown = error => ({ ok: false, delivered: null, status: 'unknown', retry_safe: false, forwarded: true, error, note: 'Delivery outcome unknown. Inspect the target transcript; do not resend automatically.' })

  let enq = null
  try {
    enq = await relay(target.connectionId, '/enqueue', { method: 'POST', body: { request }, timeoutMs: FORWARD_ENQUEUE_TIMEOUT_S * 1000 })
  } catch {
    // The POST may have landed. Only fall back once the request is provably not there.
    const st = await status()
    if (!st) return unknown('Lost the forwarding acknowledgement and could not check it')
    if (st.state === 'unknown') return null
    if (st.state === 'pending' && (await withdraw())) return null
    enq = { ok: true }
  }
  if (!enq?.ok) return null

  const started = Date.now()
  // Never past the sender's whole wait: an answer after it reaches nobody.
  const deadline = Math.min(budgetEnd, started + FORWARD_ROUND_MS + Math.min(600, Math.max(0, farWait)) * 1000)
  while (Date.now() < deadline) {
    await sleep(FORWARD_POLL_MS)
    const st = await status()
    if (st?.state === 'done') return shortened({ ...(st.result || { ok: false, error: 'empty forwarded result' }), forwarded: true })
    if (st?.state === 'pending' && Date.now() - started > FORWARD_PICKUP_MS && (await withdraw())) return null
  }
  return unknown(`The target gateway's Desktop did not finish the forwarded send in time`)
}

let lastHomeBeat = 0

// ── loaded-version stamp ─────────────────────────────────────────────────────
// Which plugin.js this Desktop is RUNNING vs. what is on its disk now, as git blob shas (compare with
// `git rev-parse origin/main:desktop-plugins/session-mentions/plugin.js`). Sent on every drain and
// kept in the gateway's couriers/<device>.json, so `relay_files.py couriers` shows a stale renderer
// (loaded != disk: the Desktop missed a reload) or a Mac whose checkout is behind (disk != main).
// 2026-11-02: the MacBook answered `unknown action authority_read` for 35 min after a git pull had
// landed the action, and nothing showed it was running old code.
// `loaded` is read from disk right after this module registers: a write landing in that instant
// stamps the new sha early, but the same write then reloads the module anyway.
const STAMP_DISK_RECHECK_MS = 60_000
let pluginStamp = { loaded: '', disk: '', loadedAt: 0, diskAt: 0 }
let ownFile = ''

/** git's blob id for `text` (sha1 of "blob <bytes>\0<bytes>"), or '' without WebCrypto. */
export async function gitBlobSha(text) {
  const subtle = globalThis.crypto?.subtle
  if (!subtle) return ''
  const body = new TextEncoder().encode(String(text))
  const head = new TextEncoder().encode(`blob ${body.length}\0`)
  const buf = new Uint8Array(head.length + body.length)
  buf.set(head)
  buf.set(body, head.length)
  return [...new Uint8Array(await subtle.digest('SHA-1', buf))].map(b => b.toString(16).padStart(2, '0')).join('')
}

/** Blob sha of this plugin's plugin.js as it is on disk now ('' when the shell can't say). */
async function diskSourceSha() {
  const desktop = globalThis.window?.hermesDesktop
  if (!desktop) return ''
  if (!ownFile) {
    const root = typeof desktop.desktopPluginsRoot === 'function' ? await desktop.desktopPluginsRoot() : ''
    if (!root) return ''
    ownFile = `${String(root).replace(/[\\/]+$/, '')}/${PLUGIN_ID}/plugin.js`
  }
  const read = typeof desktop.readPluginSource === 'function' ? await desktop.readPluginSource(ownFile) : await desktop.readFileText?.(ownFile)
  if (!read || typeof read.text !== 'string' || read.truncated) return ''
  return gitBlobSha(read.text)
}

/** Stamp the loaded sha (at register) or refresh the disk sha (at most once a minute). */
export async function refreshPluginStamp({ loaded = false } = {}) {
  if (!loaded && Date.now() - pluginStamp.diskAt < STAMP_DISK_RECHECK_MS) return pluginStamp
  const stamp = pluginStamp
  const sha = await diskSourceSha().catch(() => '')
  if (loaded) {
    stamp.loaded = sha
    stamp.loadedAt = Date.now()
  }
  stamp.disk = sha || stamp.disk
  stamp.diskAt = Date.now()
  return stamp
}

export const pluginStampOf = () => ({ ...pluginStamp })

/** ` (plugin.js loaded <sha8>, on disk <sha8>)` for refusals, so a stale Desktop says so. */
const stampNote = () =>
  pluginStamp.loaded ? ` (session-mentions plugin.js loaded ${pluginStamp.loaded.slice(0, 8)}, on disk ${(pluginStamp.disk || '?').slice(0, 8)})` : ''

/** Drain query: home flag, plus (once this Mac's device name is known) who is draining and every
 *  gateway name it can reach, so the gateway hands it only requests it can serve, and which
 *  plugin.js this Desktop runs (see the stamp above). */
export function outboxPath(conn, conns) {
  return `/outbox${courierQuery(conn, conns)}`
}

/** The courier's liveness ping: the same parameters as a drain, but the gateway only refreshes the record. */
export function pingPath(conn, conns) {
  return `/ping${courierQuery(conn, conns)}`
}

function courierQuery(conn, conns) {
  const q = []
  if (isHome(conn)) q.push('home=1')
  const me = conns.find(isHome)
  if (me?.device) {
    q.push(`courier=${enc(me.device)}`, `aliases=${enc(me.aliases.join(','))}`, `reach=${enc(reachNames(conns).join(','))}`, 'replay_user_terminal=1')
    if (pluginStamp.loaded) {
      q.push(`plugin=${enc(pluginStamp.loaded)}`, `plugin_disk=${enc(pluginStamp.disk)}`, `plugin_at=${Math.round(pluginStamp.loadedAt / 1000)}`)
    }
  }
  return q.length ? `?${q.join('&')}` : ''
}

/** This Desktop's own machine. Its backend owns the chats open in this Desktop's windows. */
const isHome = conn => conn?.kind === 'local'

export async function courierTick() {
  void refreshPluginStamp()
  const conns = await connections()
  {
    const home = conns.find(isHome)
    if (home && Date.now() - lastHomeBeat >= HOME_BEAT_MS) {
      // Tell this gateway its own courier is alive, so other Macs' Desktops (which reach it through
      // a non-owning serve process) leave its outbox to us. Plain /result, so it also works on a
      // backend that predates the home-courier gate.
      lastHomeBeat = Date.now()
      void relay(home.id, '/result', { method: 'POST', body: { id: HOME_COURIER_ID, result: { at: Date.now() / 1000 } }, timeoutMs: HOME_BEAT_TIMEOUT_MS }).catch(() => {
        lastHomeBeat = 0
      })
    }
    const now = Date.now()
    pruneFeeds(conns)
    await Promise.all(
      conns.map(conn => {
        const backoff = (courierState.get(conn.id)?.until || 0) > now
        if (!pushLive(conn.id, now)) return backoff ? null : drainConnection(conn, conns)
        if (now - (lastDrainAt.get(conn.id) || 0) >= SAFETY_POLL_MS) return backoff ? null : drainConnection(conn, conns)
        if (now - (lastPingAt.get(conn.id) || 0) >= COURIER_PING_MS) return pingConnection(conn, conns)
        return null
      })
    )
  }
}

/** True while `connectionId`'s gateway outbox pushes (or their heartbeats) reach this window. */
export function pushLive(connectionId, now = Date.now()) {
  const at = pushAt.get(connectionId)
  return at != null && now - at <= PUSH_STALE_MS
}

/** Record the feed a connection's OWN /outbox or /ping reply named. Never called from an event. */
function learnFeed(feed, connectionId) {
  if (typeof feed !== 'string' || !feed) return
  for (const [f, ids] of feedConns) if (f !== feed) ids.delete(connectionId) // one feed per connection
  if (!feedConns.has(feed)) feedConns.set(feed, new Set())
  feedConns.get(feed).add(connectionId)
  connFeed.set(connectionId, feed)
}

/** `plugin.session-mentions.outbox` {feed, seq[, heartbeat, pending]}: find the connection(s) it came from, mark
 *  them push-live when that is certain and, for a push or a heartbeat with `pending`, drain them now.
 *  Attribution: `feed` names a gateway's outbox (host + path hash) and is checked against the feed each connection's
 *  OWN /outbox or /ping reply named (an event never teaches a mapping). The event's `connectionId` tag is trusted
 *  only when it agrees with that: core stamps primary-socket events with the ACTIVE connection's id, so while a hub
 *  chat is active this Mac's own gateway pushes arrive tagged `hub`; believing the tag would drain hub and leave the
 *  local request sitting past the pickup timeouts.
 *   - tag whose own feed equals `feed`: that connection is push-live; every connection with that feed is drained
 *     (two connections to one outbox, or a cloned image's twin, get the drain too, but only the tag is vouched for);
 *   - otherwise by `feed`: one connection -> it, push-live; several (gateways cloned from one image share a feed) ->
 *     drain them all (a spare drain claims nothing it shouldn't) but mark none push-live, so each keeps its 3 s
 *     fallback drain rather than trusting pushes that may be another gateway's;
 *   - no connection has answered with `feed`, but the tag names a connection whose feed is not known yet: drain that
 *     one, not push-live (its fallback drain learns the feed within COURIER_INTERVAL_MS);
 *   - nothing matches: ignored; the fallback drain is due within COURIER_INTERVAL_MS anyway. */
export function attributeOutboxEvent(ev) {
  const p = ev?.payload
  const feed = typeof p?.feed === 'string' ? p.feed : ''
  const tag = typeof ev?.connectionId === 'string' && ev.connectionId ? ev.connectionId : ''
  const byFeed = feed ? feedConns.get(feed) : null
  if (tag && feed && connFeed.get(tag) === feed) return { ids: new Set([tag, ...(byFeed || [])]), live: new Set([tag]) }
  if (byFeed?.size) return { ids: new Set(byFeed), live: byFeed.size === 1 ? new Set(byFeed) : new Set() }
  if (tag && !connFeed.has(tag)) return { ids: new Set([tag]), live: new Set() }
  return { ids: new Set(), live: new Set() }
}

/** Forget feeds and push state of connections no longer in the list, so a removed connection can't make a feed
 *  look shared (which would stop its twin from becoming push-live). */
export function pruneFeeds(conns) {
  const present = new Set((conns || []).map(c => c.id))
  for (const [feed, ids] of feedConns) {
    for (const id of ids) if (!present.has(id)) ids.delete(id)
    if (!ids.size) feedConns.delete(feed)
  }
  for (const map of [connFeed, pushAt, lastDrainAt, lastPingAt]) for (const id of map.keys()) if (!present.has(id)) map.delete(id)
}

export async function onOutboxEvent(ev) {
  const p = ev?.payload
  if (!p || typeof p !== 'object') return
  const conns = await connections()
  pruneFeeds(conns)
  const { ids, live } = attributeOutboxEvent(ev)
  if (!ids.size) return
  const now = Date.now()
  for (const id of live) pushAt.set(id, now)
  // A heartbeat that says a request waits: the push for it was lost (socket reconnect) or never sent. Drain.
  if (p.heartbeat && !p.pending) return
  await Promise.all(conns.filter(c => ids.has(c.id)).map(c => drainConnection(c, conns, { push: true })))
}

const requestInflight = new Set()

/** Claim and perform this connection's requests. One drain in flight per connection: a call while one runs
 *  (a burst of pushes) is folded into ONE more drain after it, which sees everything that arrived meanwhile. */
export async function drainConnection(conn, conns, { push = false } = {}) {
  if (courierInflight.has(conn.id)) {
    if (push) drainAgain.add(conn.id) // a timer tick just skips: the drain in flight is its drain
    return
  }
  courierInflight.add(conn.id)
  let res
  try {
    res = await relay(conn.id, outboxPath(conn, conns), { timeoutMs: 10_000 })
  } catch (error) {
    const msg = String(error?.message || error)
    courierState.set(conn.id, { until: Date.now() + (/404|not found/i.test(msg) ? UNSUPPORTED_BACKOFF_MS : ERROR_BACKOFF_MS) })
    // A push-live connection whose drain failed is due again after the backoff, not at the next safety poll:
    // the push that asked for it will not repeat. That retry also covers any push that came in meanwhile.
    lastDrainAt.delete(conn.id)
    drainAgain.delete(conn.id)
    return
  } finally {
    courierInflight.delete(conn.id)
  }
  courierState.delete(conn.id)
  lastDrainAt.set(conn.id, Date.now())
  lastPingAt.set(conn.id, Date.now())
  learnFeed(res?.feed, conn.id)
  for (const req of Array.isArray(res?.requests) ? res.requests : []) {
    const requestKey = `${conn.id}\0${req.id}`
    if (requestInflight.has(requestKey)) continue
    requestInflight.add(requestKey)
    // Don't block the drain on a long send-and-wait. A restarted renderer can recover terminal
    // starts; within this renderer, concurrent drains must not run the same request in parallel.
    void (async () => {
      let result
      try {
        result = await performRequest(req, conn.id, conns)
      } catch (error) {
        result = { ok: false, error: String(error?.message || error) }
      }
      // Keyed by request id, so a repeat is harmless; one dropped POST strands the remote agent
      // until its wait runs out ("claimed the request but sent no answer in time").
      for (const delay of RESULT_RETRY_MS) {
        try {
          await api(conn.id, `/api/plugins/${PLUGIN_ID}/result`, { method: 'POST', body: { id: req.id, result } })
          break
        } catch {
          if (delay == null) break
          await sleep(delay)
        }
      }
    })().finally(() => requestInflight.delete(requestKey))
  }
  if (drainAgain.delete(conn.id)) await drainConnection(conn, conns, { push: true })
}

/** Liveness between drains on a push-live connection: refresh couriers/<device>.json, claim nothing. A failure is
 *  retried on the next tick (COURIER_PING_MS + tick + timeout x2 stays under the gateway's 20 s window). */
async function pingConnection(conn, conns) {
  if (pingInflight.has(conn.id)) return
  pingInflight.add(conn.id)
  try {
    const res = await relay(conn.id, pingPath(conn, conns), { timeoutMs: PING_TIMEOUT_MS })
    lastPingAt.set(conn.id, Date.now())
    learnFeed(res?.feed, conn.id)
  } catch {
    // next tick tries again
  } finally {
    pingInflight.delete(conn.id)
  }
}

export const courierStateForTests = () => ({ feedConns, pushAt, lastDrainAt, lastPingAt })

// ── plugin ───────────────────────────────────────────────────────────────────

/** setInterval on a dedicated worker; returns a stop function, or null when workers are unavailable. */
export function workerTicker(fn, ms) {
  try {
    if (typeof Worker !== 'function' || typeof Blob !== 'function' || typeof URL?.createObjectURL !== 'function') return null
    const url = URL.createObjectURL(new Blob([`setInterval(() => postMessage(0), ${Number(ms) || 3000})`], { type: 'text/javascript' }))
    const worker = new Worker(url)
    worker.onmessage = () => fn()
    return () => {
      worker.terminate()
      URL.revokeObjectURL(url)
    }
  } catch {
    return null
  }
}

export default {
  id: PLUGIN_ID,
  name: 'Session Mentions',
  register(ctx) {
    const inst = (instance = newInstance())
    ctx.onDispose?.(() => disposeInstance(inst))
    rowCache.clear()
    taskCache.clear()
    courierState.clear()
    drainAgain.clear()
    feedConns.clear()
    connFeed.clear()
    pushAt.clear()
    lastDrainAt.clear()
    lastPingAt.clear()
    lastHomeBeat = 0
    connCache = { at: 0, rows: [] }
    deviceCache = { at: 0, info: null }
    // Once per module: a disable/enable re-registers the SAME code, so the disk read then is not it.
    if (!pluginStamp.loadedAt) void refreshPluginStamp({ loaded: true })
    loadWarm()
    refreshStale()
    refreshStaleTasks()

    const timers = []
    const every = (fn, ms) => {
      const t = typeof ctx.setInterval === 'function' ? ctx.setInterval(fn, ms) : setInterval(fn, ms)
      timers.push(t)
    }
    // The courier must keep its cadence while the window is hidden and idle: Chromium then
    // throttles main-thread timers to ~1/min, which starved the home heartbeat (other Macs'
    // couriers took over again) and left requests waiting a minute. A dedicated worker's timer
    // is not throttled that way, and its messages are not timers.
    const stopWorker = typeof ctx.onDispose === 'function' ? workerTicker(() => void courierTick(), COURIER_INTERVAL_MS) : null
    if (stopWorker) ctx.onDispose(stopWorker)
    else every(() => void courierTick(), COURIER_INTERVAL_MS)

    // sessions.changed fires every ~1-2 s while any turn streams, and a forced fetch of the
    // active (primary) connection makes Desktop main fan /api/sessions out to EVERY connected
    // gateway, up to 5 pages each: ~1,500 backend list reads per 40 s on a 20-gateway Desktop
    // (laptop-1 2026-10-30). Capping that at one idle refresh per 30 s still polled: on a gateway
    // where some session changes every second it was 74% of the hub's /api/profiles/sessions
    // requests (2026-11-26), with nobody typing @. The @ list only needs to be fresh when it is
    // used, so a change arms no timer: it marks rows pending and provide() refreshes them, at most
    // once per TYPING_REFRESH_MIN_MS while changes keep arriving. A lost event is covered by
    // refreshStale() in provide(), which re-reads rows older than STALE_MS.
    let lastForcedAt = 0
    let changePending = false
    flushPendingChange = () => {
      if (!changePending || Date.now() - lastForcedAt < TYPING_REFRESH_MIN_MS) return
      changePending = false
      lastForcedAt = Date.now()
      const conn = primaryGateway(connCache.rows)
      if (conn) void fetchRows(conn, true)
    }
    const onChanged = () => {
      changePending = true
    }
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host.onEvent
    const off = subscribe('sessions.changed', onChanged)
    // Outbox pushes: drain the gateway that has work at once (an event, not a timer, so a hidden window gets it too).
    const offOutbox = subscribe(OUTBOX_EVENT, ev => void onOutboxEvent(ev).catch(() => {}))

    ctx.onDispose?.(() => {
      if (typeof off === 'function') off()
      if (typeof offOutbox === 'function') offOutbox()
      if (typeof ctx.setInterval !== 'function') timers.forEach(t => clearInterval(t))
    })

    ctx.register({
      id: 'session-mention-middleware',
      area: COMPOSER_AREAS.middleware,
      data: {
        handler: async draft => {
          if (!draft || typeof draft.text !== 'string') return draft
          const text = fixDraftText(draft.text)
          if (TELL_RE.test(text)) {
            const outcome = await handleTell(text)
            if (outcome === 'sent') setTimeout(() => void host.composer?.setDraft?.(null, ''), 60)
            return null // consumed: never reaches the agent
          }
          return { ...draft, text }
        }
      }
    })

    if (typeof MutationObserver !== 'undefined' && typeof document !== 'undefined') {
      const observer = new MutationObserver(records => {
        for (const r of records) {
          for (const node of r.addedNodes) {
            if (node.nodeType !== 1) continue
            if (node.matches?.('span.ref[data-ref-kind="session"]')) fixChip(node)
            else fixAllChips(node)
          }
        }
      })
      observer.observe(document.body, { childList: true, subtree: true })
      fixAllChips()
      ctx.onDispose?.(() => observer.disconnect())
    }

    ctx.register({
      id: 'session-mention-completions',
      area: COMPOSER_AREAS.atCompletions,
      data: {
        provide: query => {
          flushPendingChange()
          refreshStale()
          const conns = connCache.rows
          const status = fetchStatus(rowCache, rowInflight, rowErrors, conns)
          return sessionItems(cachedRows(), query, { active: activeConnectionId(conns), conns, exclude: focusedIds(), status })
        },
        // Titles have spaces: core keeps the popover open across one while rows still match.
        multiWord: true,
        subscribe: subscribeRows
      }
    })

    ctx.register({
      id: 'task-mention-completions',
      area: COMPOSER_AREAS.atCompletions,
      data: {
        provide: query => {
          refreshStaleTasks()
          const conns = connCache.rows
          const status = fetchStatus(taskCache, taskInflight, taskErrors, conns)
          return taskItems(cachedTasks(), query, { active: activeConnectionId(conns), conns, status })
        },
        multiWord: true,
        subscribe: subscribeRows
      }
    })
  }
}
