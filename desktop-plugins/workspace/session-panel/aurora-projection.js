// Canonical owner-qualified Aurora projection transport and cache. No UI inference.
import { host } from '@hermes/plugin-sdk'
const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
const log = (...a) => console.info('[session-panel]', ...a)
export const panelRoute = () => {
  const owner = host.state?.focusedSessionOwner?.get?.()
  return {
    connectionId: owner ? owner.connectionId : host.state?.connectionId?.get?.() || null,
    profile: owner ? (owner.targetProfile || owner.profile || 'default') : (host.state?.profile?.get?.() || 'default'),
    session: host.state?.focusedStoredSessionId?.get?.() || null
  }
}
export const routeKey = r => JSON.stringify([r.connectionId || '', r.profile, r.session])

const RECENT_KEY = 'hermes.sessionPanel.recent.v1'
export const WARM_RECENT = 8
// [daveey 2026-11-20] "pre-compute the status panels ... so most switches are instant". Besides the chats you
// focused, the sidebar's chats are kept warm too (one never opened in this window included).
// [daveey 2026-11-22] "clicking on a session takes forever to compute the status panel": 12 sidebar chats were
// warm, every other click waited for the gateway. Now the whole sidebar is, most recently active first, up to
// what one registration carries (200 chats a request; the gateway watches 400 across its Desktops).
export const WARM_SIDEBAR = 180
export const WARM_MAX = 190
export const MODEL_CACHE_MAX = 400
export function readRecent() {
  try { const v = JSON.parse(window.localStorage.getItem(RECENT_KEY) || '[]'); return Array.isArray(v) ? v.filter(r => r?.connectionId && r?.session) : [] } catch { return [] }
}
/** Put a focused chat at the head of the recent list (deduped by route, capped). */
export function noteRecent(route) {
  if (!route?.connectionId || !route?.session) return
  const key = routeKey(route)
  const next = [{ connectionId: route.connectionId, profile: route.profile || 'default', session: route.session }, ...readRecent().filter(r => routeKey(r) !== key)].slice(0, WARM_RECENT)
  try { window.localStorage.setItem(RECENT_KEY, JSON.stringify(next)) } catch {}
}

/** The chats kept warm: recently focused first, then the most recently active sidebar chats (not archived), deduped,
 *  at most WARM_MAX. `rows` = Desktop's sidebar rows (`host.sessions.rows`). */
export function warmTargets(rows = (() => { try { return host?.sessions?.rows?.get?.() || [] } catch { return [] } })()) {
  const out = [], seen = new Set()
  const add = r => { const k = routeKey(r); if (!seen.has(k) && out.length < WARM_MAX) { seen.add(k); out.push(r) } }
  readRecent().forEach(add)
  ;(Array.isArray(rows) ? rows : [])
    .filter(r => r && !r.archived && str(r.id) && str(r.connection_id))
    .sort((a, b) => (Number(b.last_active) || 0) - (Number(a.last_active) || 0))
    .slice(0, WARM_SIDEBAR)
    .forEach(r => add({ connectionId: str(r.connection_id), profile: str(r.profile) || 'default', session: str(r.id) }))
  return out
}


export const FEED_PATH = '/api/plugins/session-panel/changes'
export const FEED_EVENT = 'plugin.session-panel.changed'
export const FEED_CATCHUP_MS = 60_000
export const FEED_STALE_MS = 60_000 // three missed 20 s heartbeats
const FEED_UNSUPPORTED_RETRY_MS = 10 * 60_000
// A backend that just started answers 503 (Retry-After: 1) until its feed exists: ask again shortly, a few times.
export const FEED_STARTING = { retryMs: 1_000, tries: 3 }
export const feeds = new Map()      // JSON [connectionId, profile] -> { connectionId, profile, feed, epoch, rev, sessions, liveAt, unsupported, at }
const feedFlights = new Map() // same key -> the catch-up in flight
export const connKey = (connectionId, profile) => JSON.stringify([connectionId || '', profile || 'default'])
// One desktop.log line per feed state change (registered, no backend half, pushes started), like open-timing:
// `[panel-feed] <connection>/<profile> <state> ...`.
export const feedLog = msg => { try { window.hermesDesktop?.logLine?.(`[panel-feed] ${msg}`) } catch {} }
export const unsupportedFeed = route => feeds.get(connKey(route?.connectionId, route?.profile))?.unsupported === true
/** Model coverage is separate from mounted presentation ownership. */
export function covers(route) {
  return !!route?.connectionId && !!route?.session && !unsupportedFeed(route) && !!cachedModel(route)
}
/** True while `route`'s gateway feed pushes (or heartbeats) reach this window. */
export function feedIsLive(route, nowMs = Date.now()) {
  const st = route?.connectionId ? feeds.get(connKey(route.connectionId, route.profile)) : null
  return !!st?.liveAt && !st.unsupported && nowMs - st.liveAt <= FEED_STALE_MS
}
/** True while `route`'s gateway feed is live and its last push vouched for this chat. */
export function feedVouches(route, nowMs = Date.now()) {
  const st = route?.connectionId ? feeds.get(connKey(route.connectionId, route.profile)) : null
  return feedIsLive(route, nowMs) && !!st?.fresh?.includes(route.session)
}
const modelVersions = new Map()
export const REFRESH_COOLDOWN_MS = 3_000
const refreshCooldowns = new Map() // scope -> last decision-refresh timestamp (ms)
export const resetProjectionForTests = () => { feeds.clear(); feedFlights.clear(); feedQueued.clear(); passFlights.clear(); modelCache.clear(); healthCache.clear(); modelVersions.clear(); refreshCooldowns.clear() }

/** Cache only the model. Missing/unsupported models invalidate this exact scope; raw cards are never a fallback. */
export function ingestBundle(connectionId, profile, b, version = null) {
  if (!connectionId || !b?.session) return false
  profile = profile || 'default'
  const scope = routeKey({ connectionId, profile, session: b.session })
  const old = modelVersions.get(scope)
  if (version && old?.feed === version.feed && old?.epoch === version.epoch && old.rev > version.rev) return false
  if (version) {
    modelVersions.delete(scope)
    modelVersions.set(scope, { feed: version.feed, epoch: version.epoch, rev: version.rev })
    if (modelVersions.size > MODEL_CACHE_MAX) modelVersions.delete(modelVersions.keys().next().value)
  }
  modelCache.delete(scope)
  healthCache.delete(scope)
  if (validModel(b.model)) {
    modelCache.set(scope, b.model)
    if (modelCache.size > MODEL_CACHE_MAX) modelCache.delete(modelCache.keys().next().value)
    if (b.panel_health && typeof b.panel_health === 'object') {
      healthCache.set(scope, b.panel_health)
      if (healthCache.size > MODEL_CACHE_MAX) healthCache.delete(healthCache.keys().next().value)
    }
  }
  modelChanged()
  return true
}

/** Heartbeats attest transport freshness only; they do not reinterpret a model. */
function confirmFeed(st, fresh, nowMs = Date.now()) {
  st.liveAt = nowMs
  st.fresh = Array.isArray(fresh) ? fresh : []
  modelChanged()
}

/** The chats to watch, per gateway connection: the focused chat first, then warmTargets(). */
export function feedTargets(rows) {
  const out = new Map()
  const focused = panelRoute()
  for (const r of [focused, ...warmTargets(rows)]) {
    if (!r?.connectionId || !r?.session) continue
    const key = connKey(r.connectionId, r.profile)
    if (!out.has(key)) out.set(key, { connectionId: r.connectionId, profile: r.profile || 'default', sessions: [] })
    const t = out.get(key)
    if (!t.sessions.includes(r.session)) t.sessions.push(r.session)
  }
  return [...out.values()]
}

/** Register `target.sessions` with its gateway's feed and apply what changed since our last revision. One in flight
 *  per connection (a later call waits for it). False when the gateway has no feed or the call failed. */
const feedQueued = new Map() // connection key -> the one catch-up waiting its turn ({ target, opts, p })
export function feedCatchUp(target, opts = {}) {
  const key = connKey(target?.connectionId, target?.profile)
  // One waiting catch-up per connection: later calls merge into it (their chats and flags), so a stalled gateway
  // never builds a queue.
  const q = feedQueued.get(key)
  if (q) {
    q.target.sessions = [...new Set([...(q.target.sessions || []), ...(target?.sessions || [])])]
    q.opts.full = q.opts.full || !!opts.full
    q.opts.reset = q.opts.reset || !!opts.reset
    q.opts.preserveCoverage = q.opts.preserveCoverage || !!opts.preserveCoverage
    return q.p
  }
  const entry = { target: { ...target, sessions: [...(target?.sessions || [])] }, opts: { ...opts } }
  const before = feedFlights.get(key) || Promise.resolve()
  // Chained: each runs after the one before it for this connection has answered (never two at once).
  entry.p = before.catch(() => {}).then(() => {
    if (feedQueued.get(key) === entry) feedQueued.delete(key)
    return feedCatchUpNow(entry.target, entry.opts)
  }).catch(e => { log('feed catch-up failed', key, e?.message || e); return false })
  feedQueued.set(key, entry)
  const tail = entry.p.finally(() => { if (feedFlights.get(key) === tail) feedFlights.delete(key) })
  feedFlights.set(key, tail)
  return entry.p
}

async function feedCatchUpNow(target, { nowMs = Date.now(), reset = false, full = false, preserveCoverage = false, attempt = 0 } = {}) {
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!bridge || !target?.connectionId || !target.sessions?.length) return false
  const profile = target.profile || 'default'
  const key = connKey(target.connectionId, profile)
  const st = feeds.get(key)
  // Resolve after preceding flights complete: their watched set may have changed while queued.
  if (preserveCoverage) target = { ...target, sessions: [...new Set([...target.sessions, ...(st?.sessions || [])])] }
  if (st?.unsupported && nowMs - st.at < FEED_UNSUPPORTED_RETRY_MS) return false
  const unsupported = why => {
    if (!st?.unsupported) feedLog(`${target.connectionId}/${profile} no-feed ${why}`)
    feeds.set(key, { connectionId: target.connectionId, profile, unsupported: true, reason: why, at: nowMs })
    modelChanged()
    return false
  }
  const sameFeed = !reset && st && !st.unsupported
  let r
  try {
    r = await bridge({ path: FEED_PATH, method: 'POST', connectionId: target.connectionId, profile, timeoutMs: 15_000,
      body: { sessions: target.sessions.slice(0, 200), since: sameFeed && !full ? st.rev || 0 : 0, epoch: sameFeed ? st.epoch || null : null, response_encoding: 'gzip' } })
  } catch (e) {
    // The Desktop bridge rejects a 404 with "404: ...": this gateway has no backend half.
    if (/^404\b/.test(String(e?.message || ''))) return unsupported('404')
    if (/^503\b/.test(String(e?.message || '')) && attempt < FEED_STARTING.tries) {
      await new Promise(done => setTimeout(done, FEED_STARTING.retryMs))
      return feedCatchUpNow(target, { reset, full, preserveCoverage, attempt: attempt + 1 })
    }
    log('feed catch-up failed', target.connectionId, e?.message || e)
    return false
  }
  if (!r || r.profile_unsupported || typeof r.epoch !== 'string') return unsupported(r?.profile_unsupported ? 'profile_unsupported' : 'no epoch')
  const cur = feeds.get(key)
  if (cur && !cur.unsupported && cur.epoch === r.epoch && cur.feed === r.feed && Number(r.rev) < cur.rev) {
    // A push for a later revision landed while this request was out: keep it, drop this older answer's bundles.
    if (feedIsLive(cur, nowMs)) {
      cur.sessions = [...new Set([...(cur.sessions || []), ...target.sessions])]
      return true
    }
    // No pushes reach us and the gateway is behind what we hold: it carried the feed on from an older snapshot (a
    // restart). Waiting for it to pass our revision could take hours: start over with it instead.
    if (!reset) {
      feedLog(`${target.connectionId}/${profile} behind rev=${r.rev} < ${cur.rev}: reset`)
      return feedCatchUpNow(target, { nowMs, reset: true, full, preserveCoverage })
    }
  }
  const next = { connectionId: target.connectionId, profile, feedProfile: str(r.profile) || profile, feed: r.feed, epoch: r.epoch, rev: Number(r.rev) || 0,
    sessions: [...target.sessions], liveAt: cur?.feed === r.feed && cur?.epoch === r.epoch ? cur.liveAt : 0, at: Date.now() }
  feeds.set(key, next)
  if (cur?.unsupported) modelChanged()
  if (cur?.epoch !== r.epoch || cur?.feed !== r.feed) feedLog(`${target.connectionId}/${profile} registered feed=${r.feed} epoch=${r.epoch} rev=${next.rev} watching=${target.sessions.length} bundles=${Object.keys(r.bundles || {}).length}`)
  next.fresh = cur?.feed === r.feed && cur?.epoch === r.epoch ? cur.fresh || [] : []
  for (const b of Object.values(r.bundles || {})) ingestBundle(target.connectionId, profile, b, r)
  return true
}

/** One pushed batch or heartbeat: apply it when it continues our revision chain, else catch up. Exported for tests. */
export function onFeedEvent(ev) {
  const p = ev?.payload
  if (!p || typeof p.feed !== 'string') return
  // Matched on the gateway's own name for its profile (it may call it 'custom' where the Desktop says 'default').
  const st = [...feeds.values()].find(f => !f.unsupported && f.feed === p.feed && (f.feedProfile || 'default') === (p.profile || 'default'))
  if (!st) return // a gateway or profile this window did not register with: the next catch-up covers it
  const target = { connectionId: st.connectionId, profile: st.profile, sessions: st.sessions }
  if (p.epoch !== st.epoch) { void feedCatchUp(target, { reset: true }); return }
  const rev = Number(p.rev)
  if (!p.heartbeat && rev <= st.rev) return // already have it (a catch-up answered first or duplicate socket delivery)
  const wasLive = feedIsLive(st)
  if (p.heartbeat) {
    if (rev === st.rev) {
      if (!wasLive) feedLog(`${st.connectionId}/${st.profile} live rev=${rev} heartbeat vouched=${(p.fresh || []).length}`)
      confirmFeed(st, p.fresh)
      // Pushes just started reaching us: what the catch-up gave before was untrusted; fetch it all again, trusted.
      if (!wasLive) void feedCatchUp(target, { full: true })
    } else if (rev > st.rev) {
      if (st.catchUpRev === rev && wasLive) return
      if (!wasLive) {
        feedLog(`${st.connectionId}/${st.profile} live rev=${rev} heartbeat vouched=${(p.fresh || []).length}`)
        st.fresh = []
      }
      st.liveAt = Date.now()
      st.catchUpRev = rev
      void feedCatchUp(target).finally(() => { if (st.catchUpRev === rev) st.catchUpRev = null })
    }
    return
  }
  if (Number(p.prev) !== st.rev || (Array.isArray(p.sessions) && p.sessions.length)) {
    if (st.catchUpRev === rev && wasLive) return
    if (!wasLive) feedLog(`${st.connectionId}/${st.profile} live rev=${rev} push vouched=${(p.fresh || []).length}`)
    st.fresh = []
    st.liveAt = Date.now()
    st.catchUpRev = rev
    void feedCatchUp(target).finally(() => { if (st.catchUpRev === rev) st.catchUpRev = null })
    return
  }
  if (!wasLive) feedLog(`${st.connectionId}/${st.profile} live rev=${rev} push vouched=${(p.fresh || []).length}`)
  st.rev = rev
  st.catchUpRev = null
  for (const b of Object.values(p.bundles || {})) ingestBundle(st.connectionId, st.profile, b, p)
  confirmFeed(st, p.fresh)
  if (!wasLive) void feedCatchUp(target, { full: true })
}

export const PEEK_SLICE = 50
/** Read `target.sessions`' current bundles without touching the connection's shared cursor: the answer is applied
 *  per chat, the revision chain stays where pushes and catch-ups left it. Not queued behind a catch-up in flight
 *  (a click never waits for a sidebar-wide read). True when applied, false when the call failed, null when there is
 *  no registered feed to read against or it changed (the caller catches up instead). */
export async function feedPeek(target, { timeoutMs = 5_000 } = {}) {
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!bridge || !target?.connectionId || !target.sessions?.length) return false
  const profile = target.profile || 'default'
  const key = connKey(target.connectionId, profile)
  const st = feeds.get(key)
  if (!st || st.unsupported || !st.epoch) return null
  let r
  try {
    r = await bridge({ path: FEED_PATH, method: 'POST', connectionId: target.connectionId, profile, timeoutMs,
      body: { sessions: target.sessions.slice(0, 200), since: 0, epoch: st.epoch, response_encoding: 'gzip' } })
  } catch (e) {
    log('feed peek failed', target.connectionId, e?.message || e)
    return false
  }
  const cur = feeds.get(key)
  if (!r || r.profile_unsupported || typeof r.epoch !== 'string' || r.reset || !cur || cur.unsupported || cur.epoch !== r.epoch || cur.feed !== r.feed) return null
  // Answered from a revision older than one already applied here: it may only fill chats that have no model yet.
  const revNum = Number(r.rev)
  const older = !Number.isSafeInteger(revNum) || revNum < cur.rev
  const live = feedIsLive(cur)
  const vouched = []
  for (const b of Object.values(r.bundles || {})) {
    if (older && cachedModel({ connectionId: target.connectionId, profile, session: b?.session })) continue
    if (ingestBundle(target.connectionId, profile, b, r) && !older && live && validModel(b?.model) && b.model.freshness?.trusted === true) {
      vouched.push(b.session)
    }
  }
  if (vouched.length) {
    cur.fresh = [...new Set([...(cur.fresh || []), ...vouched])]
    modelChanged()
  }
  cur.sessions = [...new Set([...(cur.sessions || []), ...target.sessions])]
  return true
}

/** Catch up every gateway once (the safety net, on load, and when the sidebar changes). A chat that joined the
 *  watched set since the last pass is read on its own: the cursor-bound catch-up returns only what changed after
 *  our revision, and its bundle may be older than that. */
// Ordinary whole-target reads share the committed reducer pass, including direct
// callers outside the canonical facade. A changed watched set keeps its own pass.
const passFlights = new Map()
export function feedPass() {
  const targets = feedTargets()
  const key = JSON.stringify(targets.map(t => [t.connectionId, t.profile, [...t.sessions].sort()]).sort())
  const prior = passFlights.get(key)
  if (prior) return prior
  const p = feedPassNow(targets).finally(() => { if (passFlights.get(key) === p) passFlights.delete(key) })
  passFlights.set(key, p)
  return p
}
export async function feedPassCommitted() {
  await Promise.allSettled([...passFlights.values()])
  return feedPass()
}
async function feedPassNow(targets) {
  const done = []
  for (const t of targets) {
    const key = connKey(t.connectionId, t.profile), before = feeds.get(key)
    if (!(await feedCatchUp(t))) continue
    done.push(t)
    const st = feeds.get(key)
    if (!before || before.unsupported || !st || st.unsupported || before.epoch !== st.epoch || before.feed !== st.feed) continue
    const known = new Set(before.sessions || [])
    const joined = t.sessions.filter(s => !known.has(s) && !cachedModel({ connectionId: t.connectionId, profile: t.profile, session: s }))
    for (let i = 0; i < joined.length; i += PEEK_SLICE) await feedPeek({ ...t, sessions: joined.slice(i, i + PEEK_SLICE) })
  }
  return done
}
export const SIDEBAR_SETTLE_MS = 500
/** Re-register when the sidebar's set of chats changes (a new chat, another gateway's list arriving), so a chat is
 *  warm before its first click instead of at the next minute's pass. Activity re-ordering alone does nothing.
 *  Returns the unsubscribe. */
export function watchSidebar(rowsAtom = host?.sessions?.rows, { pass = feedPass, setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  if (typeof rowsAtom?.subscribe !== 'function') return () => {}
  const names = () => warmTargets((() => { try { return rowsAtom.get?.() || [] } catch { return [] } })()).map(routeKey).sort().join('\n')
  let last = names(), timer = null
  const off = rowsAtom.subscribe(() => {
    if (timer != null) return
    timer = setTimer(() => {
      timer = null
      const now = names()
      if (now === last) return
      last = now
      if (typeof document === 'undefined' || !document.hidden) void pass()
    }, SIDEBAR_SETTLE_MS)
  })
  return () => { if (timer != null) clearTimer(timer); if (typeof off === 'function') off() }
}
/** Debounced per-scope interactive canonical decision refresh (POST /decision-refresh).
 *  Preserves existing board freshness if the response omits `model.freshness` (older backend / decision_projection),
 *  vouches only when live, non-older (`data.rev >= cur.rev`) and explicitly `trusted === true`, and never spams on error. */
export async function requestRefresh(route, { nowMs = Date.now(), call = null } = {}) {
  if (!route?.connectionId || !route?.session) return false
  const bridge = call || (typeof window !== 'undefined' ? window.hermesDesktop?.api : null)
  if (!bridge) return false
  const profile = route.profile || 'default'
  const key = connKey(route.connectionId, profile)
  const st = feeds.get(key)
  if (st?.unsupported) return false
  const scope = routeKey({ connectionId: route.connectionId, profile, session: route.session })
  const last = refreshCooldowns.get(scope) || 0
  if (last && nowMs >= last && nowMs - last < REFRESH_COOLDOWN_MS) return false
  refreshCooldowns.delete(scope)
  refreshCooldowns.set(scope, nowMs)
  if (refreshCooldowns.size > MODEL_CACHE_MAX) refreshCooldowns.delete(refreshCooldowns.keys().next().value)
  try {
    const data = await bridge({
      path: '/api/plugins/session-panel/decision-refresh',
      method: 'POST',
      connectionId: route.connectionId,
      profile,
      timeoutMs: 5_000,
      body: { session: route.session }
    })
    return applyDecisionRefresh(route, data)
  } catch (e) {
    log('panel refresh failed', route.connectionId, e?.message || e)
    return false
  }
}

/** Apply canonical refreshes through the same owner/revision/freshness fences,
 * whether requested interactively or following a recorded decision. */
export function applyDecisionRefresh(route, data) {
  if (!route?.connectionId || !route?.session || data?.bundle?.session !== route.session ||
      !validModel(data.bundle.model) || typeof data.feed !== 'string' ||
      typeof data.epoch !== 'string' || !Number.isSafeInteger(data.rev)) throw Error('Panel refresh unavailable')
  if (isAsksUnavailableDiagnostic(data.bundle.model.diagnostics)) throw Error('Canonical decision status unavailable')
  const profile = route.profile || 'default'
  const cur = feeds.get(connKey(route.connectionId, profile))
  if (cur && (cur.unsupported || cur.feed !== data.feed || cur.epoch !== data.epoch)) throw Error('Panel feed changed; check status')
  const prev = cachedModel({ ...route, profile })
  const model = data.bundle.model.freshness ? data.bundle.model
    : (prev?.freshness ? { ...data.bundle.model, freshness: prev.freshness } : data.bundle.model)
  const bundle = model === data.bundle.model ? data.bundle : { ...data.bundle, model }
  const applied = ingestBundle(route.connectionId, profile, bundle, data)
  if (applied && cur && feedIsLive(cur) && data.rev >= cur.rev && data.bundle.model?.freshness?.trusted === true) {
    cur.fresh = [...new Set([...(cur.fresh || []), data.bundle.session])]
    modelChanged()
  }
  return applied
}

export const FEED_FOCUS = { delays: [0, 250, 750], retryMs: [2_000, 5_000, 10_000, 15_000] }
/** Hydrate the focused model, not every warm chat. Registration is not proof of a model:
 *  a failed backend read may return an empty bundle map after successfully recording interest.
 *  Retry that cold path a few times; a peek timeout or missing feed falls through to a full catch-up.
 *  The panel keeps retrying with backoff while focused. Transport serialization still bounds one request
 *  per connection. */
export async function feedFocus(route, { wait = ms => new Promise(r => setTimeout(r, ms)), active = () => true, delays = FEED_FOCUS.delays } = {}) {
  if (!route?.connectionId || !route?.session) return false
  for (const delay of delays) {
    if (delay) await wait(delay)
    if (!active()) return false
    if (cachedModel(route)) return true
    const st = feeds.get(connKey(route.connectionId, route.profile))
    if (st?.unsupported) return false
    // One chat, read beside the shared cursor (never advancing it, never queued behind a sidebar-wide catch-up). A
    // gateway that holds no bundle yet answers empty at once, computes it first and pushes it. With no feed
    // registered yet (or a changed one) this is a full catch-up: the cursor is shared by every watched chat, so
    // its coverage is preserved at execution time. A peek timeout is not proof the chat has no bundle.
    const target = { connectionId: route.connectionId, profile: route.profile || 'default', sessions: [route.session] }
    if ((await feedPeek(target)) !== true) await feedCatchUp(target, { full: true, preserveCoverage: true })
    if (cachedModel(route)) return true
  }
  return false
}


const modelCache = new Map() // exact connection/profile/stored-session scope
export const healthCache = new Map() // exact scope -> additive bundle.panel_health sidecar
export const modelSubs = new Set()
export const modelChanged = () => modelSubs.forEach(fn => fn())
export const cachedModel = route => modelCache.get(routeKey(route)) || null
const MODEL_SECTIONS = ['needs_you', 'stuck', 'running', 'waiting', 'ready', 'done'].map(s => [s])
export const validModel = model => model?.version === 1 && !!model.header?.counts && Array.isArray(model.header?.pips) &&
  MODEL_SECTIONS.every(([section]) => Array.isArray(model.sections?.[section]))

export const isAsksUnavailableDiagnostic = diagnostics =>
  Array.isArray(diagnostics) && diagnostics.includes('aurora asks unavailable')
