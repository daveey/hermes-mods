/** Session Panel: render the hub's PanelModel v1; no local work-state inference. */
import { COMPOSER_AREAS, host, useValue } from '@hermes/plugin-sdk'
// Namespace: ContextMenu* are absent on older hosts (and in test stubs); rows then get no menu.
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const gwStr = v => (v == null ? '' : String(v))
const normGatewayName = v => gwStr(v).trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')

function hostNamesFromUrl(rawUrl) {
  try {
    const h = new URL(gwStr(rawUrl)).hostname.toLowerCase()
    if (!h || h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]') return []
    return [...new Set([normGatewayName(h.split('.')[0]), normGatewayName(h)].filter(Boolean))]
  } catch {
    return []
  }
}

function configuredGateways() {
  try {
    const rows = host.state?.gateways?.get?.()
    return Array.isArray(rows) ? rows.filter(x => x && x.id) : []
  } catch {
    return []
  }
}

function uniqueGatewayId(list, pred) {
  const hits = list.filter(pred)
  return hits.length === 1 ? hits[0].id : null
}

/** Registry connection id of a gateway name: delegates to Desktop core `host.resolveGateway` when available,
 *  falling back to matching Desktop's configured gateways on older builds. */
export function connectionForHubGateway(gateway, gateways) {
  const g = gwStr(gateway).trim()
  if (!g) return null
  if (typeof host?.resolveGateway === 'function') return host.resolveGateway(g, gateways)
  const rows = gateways === undefined ? configuredGateways() : gateways
  const list = Array.isArray(rows) ? rows.filter(x => x && x.id) : []
  if (!list.length) return null
  const low = g.toLowerCase()
  const slug = normGatewayName(g)
  const exactId = list.find(x => String(x.id).toLowerCase() === low)
  if (exactId) return exactId.id
  if (slug) {
    const slugId = uniqueGatewayId(list, x => normGatewayName(x.id) === slug)
    if (slugId) return slugId
    const byRegistry = uniqueGatewayId(list, x => normGatewayName(x.gateway) === slug)
    if (byRegistry) return byRegistry
    const byAlias = uniqueGatewayId(list, x => {
      const inline = [
        x.gateway, x.device, x.hostname,
        ...(Array.isArray(x.aliases) ? x.aliases : []),
        ...hostNamesFromUrl(x.url)
      ].flatMap(v => {
        const s = gwStr(v).trim()
        return s ? [normGatewayName(s.split('.')[0]), normGatewayName(s)] : []
      }).filter(Boolean)
      return new Set(inline).has(slug)
    })
    if (byAlias) return byAlias
  }
  const byExactLabel = uniqueGatewayId(list, x => gwStr(x.label).trim().toLowerCase() === low)
  if (byExactLabel) return byExactLabel
  if (slug) {
    const bySlugLabel = uniqueGatewayId(list, x => normGatewayName(x.label) === slug)
    if (bySlugLabel) return bySlugLabel
  }
  if (low === 'hub' || low === 'hermes-hub') {
    return list.find(x => x.id === 'hermes-hub')?.id ||
      uniqueGatewayId(list, x => x.kind !== 'local' && x.mode !== 'local' && x.id !== 'local' && /\bhub\b/i.test(`${x.id} ${x.label || ''} ${x.name || ''} ${x.host || ''}`))
  }
  if (low === 'local' || slug === 'this-device') {
    const loc = list.find(x => x.kind === 'local')
    return loc ? loc.id : null
  }
  return null
}

// A card on another gateway opens in the Kanban drawer on its owner.
export function openTaskChip(chip) {
  const open = typeof window !== 'undefined' ? window.__hermesKanbanOpenTask : null
  const gw = gwStr(chip?.gateway || chip?.gatewayId).trim()
  const connection = chip?.connectionId || (gw ? connectionForHubGateway(gw) : null)
  if (typeof open !== 'function' || !connection || !chip?.profile || !open.supportsQualifiedOwners) return false
  return open(chip.id, chip.board, connection, chip.profile) !== false
}

// Desktop's runtime loader accepts only @hermes/plugin-sdk and react imports: a sibling module
// (`./x.js`) fails the whole plugin load, so the process viewer lives here, not in its own file.
/** Resolve once per explicit open. Never fall back to the active backend for a named owner. */
export function processRoute(target, gateways, resolveConnection = connectionForHubGateway) {
  if (!target?.id || !target.session || !target.gateway || !target.profile) throw Error('Process owner is unavailable.')
  const connectionId = typeof resolveConnection === 'function' ? resolveConnection(target.gateway, gateways) : connectionForHubGateway(target.gateway, gateways)
  const list = gateways === undefined ? host.state?.gateways?.get?.() : gateways
  const gateway = list?.find(g => g?.id === connectionId)
  if (!connectionId || !gateway) throw Error('The gateway that holds this process is not connected.')
  return Object.freeze({ connectionId, mode: gateway.kind === 'local' ? 'local' : 'remote',
    profile: target.profile, targetProfile: target.profile })
}

/** Existing owner-scoped RPCs only; no shell, kill, log acknowledgement or ambient request. */
export async function readProcessView(target, route, request) {
  const attached = await request(route, 'session.resume', {session_id: target.session, lazy: true, omit_messages: true}, 30000, {spawnPriority: 'foreground'})
  if (attached?.stored_session_id !== target.session || !attached?.session_id) throw Error('The owning session changed. Refresh the panel before opening this process.')
  const result = await request(route, 'process.list', {session_id: attached.session_id}, 10000)
  if (!Array.isArray(result?.processes)) throw Error('Process status is unavailable.')
  const process = result.processes.find(p => p?.session_id === target.id)
  if (!process) throw Error('This process is no longer in the owning session’s live inventory. Its output may have expired.')
  return {id: target.id, command: String(process.command || target.id), status: String(process.status || 'unknown'),
    output: typeof process.output_tail === 'string' ? process.output_tail : '', exit_code: process.exit_code}
}

/** Read-only, explicit-refresh process viewer. Closing/switching owner cancels late presentation. */
export function ProcessView({target, route, onClose}) {
  const [value, setValue] = useState(null), [error, setError] = useState(null), [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setValue(null); setError(null)
    void readProcessView(target, route, (...args) => sdk.host.requestProfile(...args))
      .then(v => {if (active) setValue(v)}, e => {if (active) setError(String(e?.message || e))})
    return () => {active = false}
  }, [target, route, retry])
  const {Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription} = sdk
  if (!Dialog || !DialogContent || !DialogTitle) return null
  return jsx(Dialog, {open: true, onOpenChange: open => {if (!open) onClose()}, children:
    jsxs(DialogContent, {'data-process-view': target.id, 'data-selectable-text': 'true', style: {userSelect: 'text', WebkitUserSelect: 'text'}, children: [
      jsx(DialogHeader || 'div', {children: jsx(DialogTitle, {children: value?.command || target.title || target.id})}),
      jsx(DialogDescription || 'p', {children: `${target.gateway} / ${target.profile} · ${target.id}`}),
      target.detail && jsx('p', {'data-process-snapshot': '', children: `Panel observation at open: ${target.detail}`}),
      jsx('div', {role: 'status', children: error || (value ? value.status + (value.exit_code == null ? '' : ` · exit ${value.exit_code}`) : 'Loading process…')}),
      value && jsx('pre', {'data-process-output': '', style: {whiteSpace: 'pre-wrap', overflow: 'auto', maxHeight: '50vh'}, children: value.output || 'No output yet.'}),
      jsx('button', {type: 'button', onClick: () => setRetry(n => n + 1), children: 'Refresh'}),
      jsx('button', {type: 'button', onClick: onClose, children: 'Close'})
    ]})})
}

// Identical in the two standalone disk plugins; matches core lib/wait-eta.ts.
export function formatWaitDuration(seconds) {
  const s = Math.max(0, Number.isFinite(seconds) ? seconds : 0)
  for (const [size, unit] of [[86400, 'd'], [3600, 'h'], [60, 'm']]) {
    if (s >= size) {
      const value = s / size
      return unit === 'm' || value >= 10 ? `${Math.round(value)}${unit}` : `${value.toFixed(1).replace(/\.0$/, '')}${unit}`
    }
  }
  return `${Math.round(s)}s`
}
export function waitReadout(eta, now) {
  if (!eta || !['ci', 'deploy', 'clock'].includes(eta.wait_kind) || !Number.isFinite(eta.waited_since)) return null
  const waitedS = Math.max(0, now - eta.waited_since), waited = formatWaitDuration(waitedS)
  const what = `Waiting on ${{ ci: 'CI', deploy: 'deploy', clock: 'timer' }[eta.wait_kind]}`
  const source = typeof eta.estimate_source === 'string' ? eta.estimate_source.trim() : ''
  if (!Number.isFinite(eta.expected_s)) return { waited, expected: null, left: '—', over: false,
    title: `${what} · ${waited} so far · no estimate${source ? ` (${source})` : ''}` }
  const leftS = eta.expected_s - waitedS, expected = formatWaitDuration(eta.expected_s), over = leftS < 0
  const left = over ? `+${formatWaitDuration(-leftS)}` : formatWaitDuration(leftS)
  return { waited, expected, left, over,
    title: `${what} · waited ${waited} · expected ${expected}${source ? ` (${source})` : ''} · ${over ? `${left.slice(1)} over` : `${left} left`}` }
}
export function renderWaitEta(eta, now, props = {}) {
  const r = waitReadout(eta, now)
  return r && jsxs('span', { ...props, 'data-wait-eta': eta.wait_kind, title: r.title,
    style: { display: 'inline-grid', gridTemplateColumns: '4ch 5ch 5ch', columnGap: 2, alignItems: 'baseline',
      fontSize: 11, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', flex: 'none', textAlign: 'right', ...props.style },
    children: [jsx('span', { style: { opacity: .75 }, children: r.waited }),
      jsx('span', { style: { color: 'var(--muted-foreground)', textAlign: 'left', paddingLeft: 2 }, children: `/ ${r.expected ?? '?'}` }),
      jsx('span', { 'data-eta-left': '', style: { color: r.over ? '#f0883e' : eta.wait_kind === 'deploy' ? '#a371f7' : '#38bdf8' }, children: r.left })] })
}

const ID = 'session-panel'
const VERSION = 'session-panel-v33-modern-asks'
const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
// Emoji-presentation glyphs the Desktop fonts draw as tofu (a Hermes-bug title carried "⛔"); the model strips them
// too, this covers a cached older model.
const EMOJI_RANGES = [
  [0x1F000, 0x1FAFF], [0x231A, 0x231B], [0x23E9, 0x23F3], [0x23F8, 0x23FA],
  [0x25FD, 0x25FE], [0x2614, 0x2615], [0x2648, 0x2653], [0x267F, 0x267F],
  [0x2693, 0x2693], [0x26A1, 0x26A1], [0x26AA, 0x26AB], [0x26BD, 0x26BE],
  [0x26C4, 0x26C5], [0x26CE, 0x26CE], [0x26D4, 0x26D4], [0x26EA, 0x26EA],
  [0x26F2, 0x26F3], [0x26F5, 0x26F5], [0x26FA, 0x26FA], [0x26FD, 0x26FD],
  [0x2705, 0x2705], [0x270A, 0x270B], [0x2728, 0x2728], [0x274C, 0x274C],
  [0x274E, 0x274E], [0x2753, 0x2755], [0x2757, 0x2757], [0x2795, 0x2797],
  [0x27B0, 0x27B0], [0x27BF, 0x27BF], [0x2B1B, 0x2B1C], [0x2B50, 0x2B50],
  [0x2B55, 0x2B55], [0xFE0F, 0xFE0F], [0x200D, 0x200D], [0x20E3, 0x20E3]
]
export const plain = v => Array.from(str(v)).filter(c => !EMOJI_RANGES.some(([lo, hi]) => lo <= c.codePointAt(0) && c.codePointAt(0) <= hi)).join('').replace(/\s+/g, ' ').trim()
let osApi = null // ctx.os, set in register()
const log = (...a) => console.info(`[${ID}]`, ...a)
const clamp = n => ({ display: '-webkit-box', WebkitLineClamp: n, WebkitBoxOrient: 'vertical', overflow: 'hidden' })
const pill = color => ({ fontSize: 10, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', color, border: '1px solid currentColor', borderRadius: 999, padding: '1px 6px', whiteSpace: 'nowrap' })
const askLinkBtn = { background: 'none', border: 0, padding: 0, font: 'inherit', fontSize: 12, color: 'light-dark(#0969da, #58a6ff)', cursor: 'pointer' }

const panelRoute = () => {
  const owner = host.state?.focusedSessionOwner?.get?.()
  return {
    connectionId: owner ? owner.connectionId : host.state?.connectionId?.get?.() || null,
    profile: owner ? (owner.targetProfile || owner.profile || 'default') : (host.state?.profile?.get?.() || 'default'),
    session: host.state?.focusedStoredSessionId?.get?.() || null
  }
}
const routeKey = r => JSON.stringify([r.connectionId || '', r.profile, r.session])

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


const FEED_PATH = '/api/plugins/session-panel/changes'
export const FEED_EVENT = 'plugin.session-panel.changed'
export const FEED_CATCHUP_MS = 60_000
export const FEED_STALE_MS = 60_000 // three missed 20 s heartbeats
const FEED_UNSUPPORTED_RETRY_MS = 10 * 60_000
// A backend that just started answers 503 (Retry-After: 1) until its feed exists: ask again shortly, a few times.
export const FEED_STARTING = { retryMs: 1_000, tries: 3 }
const feeds = new Map()      // JSON [connectionId, profile] -> { connectionId, profile, feed, epoch, rev, sessions, liveAt, unsupported, at }
const feedFlights = new Map() // same key -> the catch-up in flight
const connKey = (connectionId, profile) => JSON.stringify([connectionId || '', profile || 'default'])
// One desktop.log line per feed state change (registered, no backend half, pushes started), like open-timing:
// `[panel-feed] <connection>/<profile> <state> ...`.
const feedLog = msg => { try { window.hermesDesktop?.logLine?.(`[panel-feed] ${msg}`) } catch {} }
const unsupportedFeed = route => feeds.get(connKey(route?.connectionId, route?.profile))?.unsupported === true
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
export const resetFeedForTests = () => { feeds.clear(); feedFlights.clear(); feedQueued.clear(); modelCache.clear(); modelVersions.clear(); provisionalDecisions.clear(); refreshCooldowns.clear() }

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
export async function feedPass() {
  const done = []
  for (const t of feedTargets()) {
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
    if (data?.bundle?.session !== route.session || !validModel(data.bundle.model) || typeof data.feed !== 'string' || typeof data.epoch !== 'string' || !Number.isSafeInteger(data.rev)) return false
    if (isAsksUnavailableDiagnostic(data.bundle.model.diagnostics)) return false
    const cur = feeds.get(key)
    if (cur && (cur.unsupported || cur.feed !== data.feed || cur.epoch !== data.epoch)) return false
    const prev = cachedModel({ connectionId: route.connectionId, profile, session: route.session })
    const model = data.bundle.model.freshness ? data.bundle.model
      : (prev?.freshness ? { ...data.bundle.model, freshness: prev.freshness } : data.bundle.model)
    const bundle = model === data.bundle.model ? data.bundle : { ...data.bundle, model }
    const applied = ingestBundle(route.connectionId, profile, bundle, data)
    if (applied && cur && feedIsLive(cur) && data.rev >= cur.rev && data.bundle.model?.freshness?.trusted === true) {
      cur.fresh = [...new Set([...(cur.fresh || []), data.bundle.session])]
      modelChanged()
    }
    return applied
  } catch (e) {
    log('panel refresh failed', route.connectionId, e?.message || e)
    return false
  }
}

/** A focused chat painted from cache while its feed does not vouch for it (no pushes reach this window, or the
 *  gateway has not confirmed it) or its cached model is stale: read it once in the background. The paint never
 *  waits for this. */
export function feedReconcile(route) {
  const cached = route?.connectionId && route?.session ? cachedModel(route) : null
  if (!cached) return null
  const vouched = feedVouches(route)
  if (vouched && !modelFreshness(cached, { vouched }).stale) return null
  return feedPeek({ connectionId: route.connectionId, profile: route.profile || 'default', sessions: [route.session] })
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


// Hub PanelModel v1 presentation and owner-qualified decisions.
const modelCache = new Map() // exact connection/profile/stored-session scope
const healthCache = new Map() // exact scope -> additive bundle.panel_health sidecar
const modelSubs = new Set()
const modelChanged = () => modelSubs.forEach(fn => fn())
export const cachedModel = route => modelCache.get(routeKey(route)) || null
const MODEL_SECTIONS = [
  ['needs_you', 'Needs you'], ['stuck', 'Stuck'], ['running', 'In progress'],
  ['waiting', 'Waiting'], ['ready', 'Ready'], ['done', 'Done']
]
const modelSmall = { fontSize: 12, lineHeight: 1.5, overflowWrap: 'anywhere' }

export const validModel = model => model?.version === 1 && !!model.header?.counts && Array.isArray(model.header?.pips) &&
  MODEL_SECTIONS.every(([section]) => Array.isArray(model.sections?.[section]))

// Palette and shapes carried over from the pre-hub panel so the cutover keeps the same look: one coloured box per
// state (header pips and row markers read as one legend), red-edged ask cards, accent-filled recommended option.
// Text colours keep >= 4.5:1 contrast on both themes via light-dark(); ACCENT_FILL carries white text.
export const SECTION_COLOR = { needs_you: '#f85149', stuck: '#f0883e', running: '#3b82f6', waiting: '#d29922', ready: '#3fb950', done: '#8b949e' }
// Light blue: work waiting on CI or a deploy (row `wait_kind`, status reason `linked_work_delivery`). Not amber
// (nothing is wrong) and not grey (something is actively producing the result).
export const DELIVERY_COLOR = '#38bdf8'
// Purple: merged work waiting for a hub deploy (`wait_kind` deploy), so it reads apart from CI/clock/card waits.
export const DEPLOY_COLOR = '#a371f7'
// Scheduled waits beyond 48 hours (or explicitly tagged deferred) render as DEFERRED instead of TIMER.
export const DEFERRED_THRESHOLD_S = 48 * 3600
const DEFERRED_REASON_RE = /\[deferred\b|\bdeferred\s+track\b/i
const parseEpochSeconds = v => {
  if (typeof v === 'number' && Number.isFinite(v) && v > 0) return v
  if (typeof v === 'string' && v.trim()) {
    const ms = Date.parse(v.trim())
    if (Number.isFinite(ms) && ms > 0) return ms / 1000
  }
  return null
}
export function isDirectlyDeferred(row, now = Date.now() / 1000) {
  if (!row || row.status === 'blocked') return false
  const b = row.blocker
  if (row.is_deferred === true || b?.is_deferred === true) return true
  const isScheduled = b?.kind === 'TIMER' || row.wait_kind === 'clock' || row.status === 'scheduled'
  if (!isScheduled) return false
  if (row.effectively_deferred === true || b?.effectively_deferred === true) return true
  const clockParts = b?.status?.clock_text?.text
  const clockDue = Array.isArray(clockParts)
    ? clockParts.find(p => p && typeof p === 'object' && p.format === 'remaining' && Number.isFinite(p.timestamp))?.timestamp
    : null
  const due = parseEpochSeconds(b?.kind === 'TIMER' ? b.status?.since : null)
    ?? parseEpochSeconds(row.scheduled_until)
    ?? parseEpochSeconds(clockDue)
  if (Number.isFinite(due) && Number.isFinite(now) && (due - now) > DEFERRED_THRESHOLD_S) return true
  const texts = [row.schedule_reason, b?.target?.label, row.detail, ...(Array.isArray(row.details) ? row.details : [])]
  return texts.some(t => typeof t === 'string' && DEFERRED_REASON_RE.test(t))
}
export function isDeferredWait(row, now = Date.now() / 1000) {
  if (!row) return false
  const b = row.blocker
  if (row.is_deferred === true || b?.is_deferred === true
    || row.effectively_deferred === true || b?.effectively_deferred === true) return true
  return isDirectlyDeferred(row, now)
}
/** Backend-selected producer wait; administrative agent decisions use ordinary blue. Live authority only (ETA). */
export const deliveryWait = item => ['ci', 'deploy', 'clock', 'card'].includes(item?.wait_kind)
/** The one wait colour category a row box and the numbered waiting square share: the live `wait_kind`, else the
 *  `last_wait_kind` a stale/unknown row last showed (colour only: no ETA, no header dot, no live producer claim). */
export const waitCategory = item => item?.wait_kind || item?.last_wait_kind || null
export const waitColor = item => {
  const kind = waitCategory(item)
  return kind === 'agent' ? SECTION_COLOR.running : kind === 'deploy' ? DEPLOY_COLOR
    : ['ci', 'clock', 'card'].includes(kind) ? DELIVERY_COLOR : SECTION_COLOR.waiting
}
const ACCENT_TEXT = 'light-dark(#0969da, #58a6ff)', ALERT_TEXT = 'light-dark(#cf222e, #ff7b72)', ACCENT_FILL = '#0969da'
const muted = { color: 'var(--muted-foreground)', fontSize: 12 }
const box = (section, row) => ({ width: 9, height: 9, borderRadius: 2, boxSizing: 'border-box', flex: 'none',
  ...(row?.attention === 'triage_overdue' ? { background: SECTION_COLOR.needs_you }
    : section === 'waiting' ? { border: `1.5px solid ${waitColor(row)}` } : { background: SECTION_COLOR[section] || SECTION_COLOR.done }) })
// Section -> shared card-square category (Desktop `CardCountSquare`), matching the row boxes' colours.
const SECTION_CATEGORY = { needs_you: 'red', stuck: 'orange', running: 'blue', ready: 'green', done: 'grey' }
export const pipCategory = pip => pip.attention === 'triage_overdue' ? 'red' : pip.section !== 'waiting' ? SECTION_CATEGORY[pip.section] || 'grey'
  : waitCategory(pip) === 'deploy' ? 'violet' : ['agent', 'ci', 'clock', 'card'].includes(waitCategory(pip)) ? 'blue' : 'amber'
// Row-box partitions, the same as the hub's `section_pips`: overdue triage red on any row, waiting rows by wait
// category, everything else the section colour. Fixed order so the hub and client expiry agree.
const WAIT_PARTITION = { agent: 'blue', ci: 'blue', clock: 'blue', card: 'blue', deploy: 'violet' }
const PARTITION_ORDER = ['red', 'blue', 'violet', 'plain']
const rowPartition = (section, row) => row?.attention === 'triage_overdue' ? 'red'
  : section === 'waiting' ? WAIT_PARTITION[waitCategory(row)] || 'plain' : 'plain'
/** One numbered square per row-box colour, each displayed row counted once. `count` is the section total
 *  (the hub's value adjusted for withdrawn rows); any rows it counts beyond those shown read as plain. */
export function sectionPips(section, rows, count = rows.length, label = section) {
  const parts = {}
  for (const row of rows) (parts[rowPartition(section, row)] ||= []).push(row)
  const extra = count - rows.length
  if (extra > 0) (parts.plain ||= []).push(...Array(extra).fill(null))
  return PARTITION_ORDER.filter(part => parts[part]?.length).map(part => {
    const members = parts[part], pip = { section, label, count: members.length }
    if (part === 'red') pip.attention = 'triage_overdue'
    if (part === 'blue' || part === 'violet') {
      const kinds = members.map(waitCategory), kind = kinds.includes('agent') ? 'agent' : kinds[0]
      pip[members.every(row => row.wait_kind) ? 'wait_kind' : 'last_wait_kind'] = kind
    }
    return pip
  })
}
const sectionsPips = (sections, counts, sourcePips = []) => MODEL_SECTIONS.filter(([key]) => counts[key] > 0).flatMap(([section, label]) =>
  sectionPips(section, sections[section], counts[section], sourcePips.find(p => p.section === section)?.label || label))
// Same look as the Desktop's shared numbered card square, for Desktops whose SDK predates `CardCountSquare`.
const SQUARE_BORDER = { red: '#ef4444', orange: '#f97316', green: '#10b981', amber: '#f59e0b', blue: '#38bdf8', grey: '#71717a', violet: '#8b5cf6' }
/** One numbered card square: the count inside an outline in the category's colour. */
export function CountSquare({ category, count }) {
  if (typeof sdk.CardCountSquare === 'function') return jsx(sdk.CardCountSquare, { category, count })
  return jsx('span', { 'data-card-colour': category, style: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    boxSizing: 'border-box', height: 16, minWidth: 16, padding: '0 2px', borderRadius: 2, flex: 'none', fontSize: 10, lineHeight: 1,
    fontVariantNumeric: 'tabular-nums', color: 'var(--ui-text-secondary, var(--muted-foreground))', fontWeight: 400,
    border: `1px solid ${SQUARE_BORDER[category] || SQUARE_BORDER.grey}` }, children: count })
}
const ghostBtn = { minHeight: 26, padding: '2px 10px', borderRadius: 6, border: '1px solid var(--border)', background: 'transparent', color: 'var(--foreground)', font: 'inherit', fontSize: 12, whiteSpace: 'nowrap' }
const PANEL_CSS = `[data-session-panel] [data-choice-letter]:not(:disabled):hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] [data-choice-letter][data-recommended-row]:not(:disabled):hover{background:color-mix(in srgb,${ACCENT_FILL} 15%,transparent)}
[data-session-panel] [data-choice-letter]:disabled{cursor:default;opacity:.6}
[data-session-panel] [data-line-row]{border-radius:5px}[data-session-panel] [data-line-row]:hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)}
[data-session-panel] [data-resolve-in-session]:not(:disabled):hover{color:${ACCENT_TEXT}!important;background:color-mix(in srgb,${ACCENT_FILL} 16%,transparent)!important}
[data-session-panel] [data-resolve-in-session][data-resolving]{animation:sp-pulse 1.6s ease-in-out infinite}
@keyframes sp-pulse{0%,100%{opacity:1}50%{opacity:.38}}
[data-session-panel] summary{cursor:pointer}`
const STATE_LABEL = { decision: 'needs your decision', needs_input: 'needs you', needs_user: 'needs you', working: 'working', done: 'done', stuck: 'stuck', idle: 'idle' }

/** Pure model -> React tree. No parsing, classification, I/O, clock or ambient state. */
/** Rows that reopen a collapsed panel: any ask or stuck item not already seen when it was collapsed. */
export const attentionKeys = model => validModel(model) ? ['needs_you', 'stuck'].flatMap(section => model.sections[section].map(row => str(row.key))) : []
const COLLAPSED_KEY = 'hermes.sessionPanel.collapsed.v2'
/** Collapsed state for one chat: the attention keys present when the user collapsed it, or null (expanded). */
export function readCollapsed(scope) {
  try { const all = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) || '{}'); return Array.isArray(all[scope]) ? all[scope] : null } catch { return null }
}
export function writeCollapsed(scope, keys) {
  try {
    const all = JSON.parse(window.localStorage.getItem(COLLAPSED_KEY) || '{}')
    if (keys) all[scope] = keys; else delete all[scope]
    // Bounded: keep the 200 most recently written chats.
    const entries = Object.entries(all).slice(-200)
    window.localStorage.setItem(COLLAPSED_KEY, JSON.stringify(Object.fromEntries(entries)))
  } catch {}
}
/** Collapsed only while every current ask/stuck row was already present when the user collapsed the panel. */
export const isCollapsed = (model, stored) => !!stored && attentionKeys(model).every(k => stored.includes(k))

/** Only display text ages locally. Never refresh evidence, classify rows or read the network. */
export function formatClockText(parts, now = Date.now() / 1000) {
  const duration = value => {
    const n = Math.max(0, Math.floor(value)), m = Math.floor(n / 60), h = Math.floor(n / 3600), d = Math.floor(n / 86400)
    return d ? `${d}d${h % 24 ? ` ${h % 24}h` : ''}` : h ? `${h}h${m % 60 ? ` ${m % 60}m` : ''}` : m ? `${m}m` : `${n}s`
  }
  return Array.isArray(parts) ? parts.map(p => {
    if (typeof p === 'string') return p
    if (!p || !Number.isFinite(p.timestamp) || p.timestamp <= 0) return ''
    const age = Math.max(0, Math.floor(now - p.timestamp))
    if (p.format === 'elapsed') return duration(age)
    if (p.format === 'remaining') return duration(p.timestamp - now)
    if (p.format === 'ago') return age < 60 ? 'just now' : age < 3600 ? `${Math.floor(age / 60)} min ago` : age < 86400 ? `${Math.floor(age / 3600)} h ago` : `${Math.floor(age / 86400)} d ago`
    return ''
  }).join('') : ''
}
export function clockRow(row, now = Date.now() / 1000) {
  const result = { ...row }
  for (const key of ['detail', 'nested_detail', 'text']) if (row.clock_text?.[key]) result[key] = formatClockText(row.clock_text[key], now)
  if (row.clock_text?.details) result.details = row.clock_text.details.map(parts => formatClockText(parts, now))
  if (row.decision) result.decision = clockRow(row.decision, now)
  const reason = row.non_running_reason
  if (reason && reason.freshness === 'current' && row.attention !== 'triage_overdue') {
    const at = reason.observed_at, until = reason.valid_until
    if (!Number.isFinite(at) || !Number.isFinite(until) || !Number.isFinite(now) || now < at || now >= Math.min(until, at + 180)) {
      result.non_running_reason = { freshness: 'unknown', disposition: 'unknown', actor: 'unknown',
        observed_at: at, valid_until: until, unknown_reason: 'dispatcher_evidence_stale' }
      result.reason = 'reason-unknown'
      result.detail = 'ready · execution reason unknown'
      result.evidence_state = 'unknown'
      result.details = ['Reason freshness: unknown', 'The dispatcher evidence has expired; inspect fresh authoritative evidence.']
      delete result.clock_text
    }
  }
  return result
}
/** Withdraw expired row presentation, never rewrite canonical status or source clocks. */
function expiryPresentation(model, sections, diagnosticExpired = false, groups = model.groups) {
  const counts = { ...model.header.counts }
  for (const [key] of MODEL_SECTIONS) counts[key] = Math.max(0, (counts[key] || 0) + sections[key].length - model.sections[key].length)
  const delivery = sections.waiting.length > 0 && sections.waiting.every(row => row.wait_kind)
  const waitKind = delivery ? (sections.waiting.some(row => row.wait_kind === 'agent') ? 'agent' : sections.waiting[0].wait_kind) : null
  // Overdue triage is fresh operational red: it survives expiry only on rows or
  // shared-blocker groups that still claim it (a group alone can own the header's red).
  const overdue = [...sections.stuck, ...(Array.isArray(groups) ? groups : [])].some(row => row?.attention === 'triage_overdue')
  // Recompute every square from the effective rows (one per row-box colour); never carry the snapshot's pips.
  const pips = sectionsPips(sections, counts, model.header.pips)
  const withdrawnDerived = diagnosticExpired && model.header.source === 'derived' && !model.header.status &&
    !counts.needs_you && !counts.stuck && !counts.running
  const { attention, ...header } = model.header
  let label = !overdue && attention === 'triage_overdue' ? str(header.label).replace(/^overdue triage · /, '') : header.label
  // "waiting on card" is a live claim about running card work: withdraw it with the rows' wait kinds.
  if (label === 'waiting on card' && waitKind !== 'card') label = 'waiting'
  return { ...model, sections, ...(Array.isArray(groups) ? { groups } : {}), header: { ...header, label, counts, pips, wait_kind: waitKind, wait_eta: null,
    ...(overdue && attention ? { attention } : {}),
    ...(withdrawnDerived ? { state: 'unknown', label: 'execution reason unknown' } : {}) } }
}
/** Expiration can withdraw diagnostic attention, never create execution or human authority. */
export function expireDiagnostics(model, now) {
  let sections = null
  for (const [key, rows] of Object.entries(model.sections || {})) {
    for (const row of rows) {
      if (!row.non_running_reason || row.non_running_reason.freshness !== 'current') continue
      const clocked = clockRow(row, now)
      if (clocked.non_running_reason?.freshness !== 'unknown') continue
      sections ||= Object.fromEntries(Object.entries(model.sections).map(([k, v]) => [k, [...v]]))
      sections[key] = sections[key].filter(v => v !== row)
      sections.ready.push(clocked)
    }
  }
  return sections ? expiryPresentation(model, sections, true) : model
}
/** One source clock for header and row freshness; heartbeats cannot renew computed_at. */
export function modelFreshness(model, { now = Date.now() / 1000, vouched = null } = {}) {
  const f = model?.freshness
  if (!f) return { stale: vouched === false, age: null } // older producers
  const age = Number.isFinite(f.computed_at) ? now - f.computed_at : null
  const ttl = Number.isFinite(f.ttl_s) && f.ttl_s > 0 ? Math.min(60, f.ttl_s) : 60
  return { stale: age === null || age < 0 || age > ttl || vouched === false || (vouched !== true && f.trusted !== true), age }
}
/** Cached native task waits lose attention/action authority with their source snapshot. */
export function expireNativeWaits(model, now, vouched) {
  if (!modelFreshness(model, { now, vouched }).stale) return model
  const sections = Object.fromEntries(Object.entries(model.sections).map(([key, rows]) => [key, []]))
  for (const [key, rows] of Object.entries(model.sections)) for (const row of rows) {
    if (key === 'done' || row.kind !== 'card' || row.non_running_reason) {
      const { attention: _stale, ...kept } = row  // a stale snapshot never claims fresh operational red
      sections[key].push(row.attention === 'triage_overdue' ? kept : row)
      continue
    }
    const { attention: _overdue, last_wait_kind: _category, transitively_stuck: _stuck, stuck_roots: _roots, ...old } = clockRow(row, now)  // stale evidence never claims fresh operational red
    sections.waiting.push({ ...old, reason: 'source-stale', evidence_state: 'unknown',
      // A row the reducer already made historical keeps its one "status unknown · last known:" prefix.
      detail: old.retained_disposition?.text
        ? `${old.retained_disposition.text} · last recorded disposition; current status unknown`
        : /^status unknown\b/.test(str(old.detail)) ? old.detail
          : `status unknown · last known: ${key === 'running' && old.detail ? `running · ${old.detail}` : old.detail || key}`,
      // client_stale marks feed-lag expiry only; producer-unknown execution keeps its own last_known (t_ac5b75b41785415c).
      ...(old.blocker ? { blocker: { ...old.blocker, last_known: true, ...(old.blocker.last_known ? {} : { client_stale: true }) } } : {}),
      details: [...(old.details || []), 'Task source freshness: stale; read current authoritative task state before acting.'],
      actions: row.actions.filter(a => ['open_card', 'open_session', 'open_working_session', 'open_url', 'open_process'].includes(a.kind)),
      options: [], decision: old.decision, wait_kind: null, wait_eta: null, clock_text: null,
      // Last-known category is colour only (no ETA, no header dot): a row last seen running keeps its blue box
      // instead of turning amber just because the feed is late.
      ...(key === 'waiting' && waitCategory(row) ? { last_wait_kind: waitCategory(row) }
        : key === 'running' ? { last_wait_kind: 'agent' } : {}) })
  }
  // Shared-blocker groups come from the same stale snapshot: they lose overdue red
  // too and keep only explicitly historical text.
  const groups = Array.isArray(model.groups) ? model.groups.map(group => {
    if (group?.attention !== 'triage_overdue') return group
    const { attention: _overdue, ...old } = group
    return { ...old, section: 'waiting', reason: 'source-stale', evidence_state: 'unknown',
      detail: `status unknown · last known: ${old.detail || 'stuck'}`,
      details: ['Task source freshness: stale; read current authoritative task state before acting.'],
      wait_kind: null, wait_eta: null, clock_text: null }
  }) : model.groups
  return expiryPresentation(model, sections, false, groups)
}
/** The three right-click entries for a row, in order. `action` is null when the row has nothing to open there
 *  (no owning chat, no dependency, or the owning chat is the one already in focus). */
export function rowMenuItems(row, currentSession = null) {
  const actions = Array.isArray(row?.actions) ? row.actions : []
  const cards = actions.filter(a => a?.kind === 'open_card' && a.target?.id)
  const own = cards.find(a => str(a.target.id) === str(row.id)) || null
  // Older producers label the dependency "Open parent card" without a role: any other card target is it.
  const dependency = cards.find(a => a.role === 'dependency') || cards.find(a => a !== own) || null
  const session = actions.find(a => a?.kind === 'open_session' && str(a.target?.session)) || null
  return [
    { key: 'session', label: 'Open session', action: session && str(session.target.session) !== str(currentSession) ? session : null },
    { key: 'card', label: 'Open card', action: own },
    { key: 'dependency', label: 'Open dependency', action: dependency },
    ...actions.filter(a => a?.kind === 'open_working_session' && a.target?.id).map(action => ({key: 'working-session', label: action.label || 'Open working session', action})),
    ...actions.filter(a => a?.kind === 'open_process' && a.target?.id).map(action => ({key: 'process', label: 'Open process', action}))
  ]
}
/** Owner-qualified identity of a bound ask row: [gateway, profile, request id]. */
const boundAsk = row => {
  if (!row?.request_id || !Number.isSafeInteger(row.request_revision)) return null
  const a = (row.actions || []).find(x => x?.kind === 'decide' && x.request_id === row.request_id && x.revision === row.request_revision && str(x.owner?.gatewayId))
  return a ? JSON.stringify([a.owner.gatewayId, a.owner.profile || 'default', row.request_id]) : null
}
/** Every bound ask the model carries: what a collapsed header still counts. */
// Overdue-triage cards (Stuck, kind 'overdue') carry bound choices exactly like asks.
export const askRows = model => [...(model?.sections?.needs_you || []).filter(r => r?.kind !== 'blocker'),
  ...(model?.sections?.stuck || []).filter(r => r?.kind === 'overdue')]
export const modelAsks = model => Object.fromEntries(askRows(model)
  .map(r => [boundAsk(r), r.request_revision]).filter(([k]) => k))
// One combined height budget for the session-status frame (rows + decision companion). The header never scrolls.
export const PANEL_MAX_HEIGHT = '55vh'
const frameStyle = { minWidth: 0, width: '100%', color: 'var(--foreground)', maxHeight: PANEL_MAX_HEIGHT, minHeight: 0,
  display: 'flex', flexDirection: 'column', overflow: 'hidden', boxSizing: 'border-box',
  borderBottom: '1px solid color-mix(in srgb, var(--border) 60%, transparent)', userSelect: 'text', WebkitUserSelect: 'text' }
// The panel mounts inside the composer form, whose assistant-ui ComposerPrimitive.Root cancels every left
// mousedown on non-interactive content (preventDefault + focus the editor). That killed drag-selection and ⌘C
// on panel text. Stop the press at the frame so the composer never sees it; buttons and menus are unaffected.
export const keepTextSelectable = event => { event.stopPropagation() }
const bodyStyle = { minHeight: 0, minWidth: 0, flex: '1 1 auto', overflowY: 'auto', overflowX: 'hidden', overscrollBehavior: 'contain' }
/** A frame with no model header (loading, unsupported, empty model): still bounded, still scrolls inside. */
export function bodyFrame(...children) {
  return jsx('section', { 'data-session-panel': '', 'data-panel-frame': 'bare', 'data-selectable-text': 'true', 'aria-label': 'Session status', onMouseDown: keepTextSelectable, style: { ...frameStyle, padding: '6px 12px 8px' },
    children: jsxs('div', { 'data-panel-body': '', style: bodyStyle, children }) })
}
const emptyCoverage = state => ({ state, collapsed: false, drawn: {}, counted: {} })
function companionFrame(companion) {
  let queue = null
  try { queue = companion?.(emptyCoverage('empty')) } catch { return null }
  return queue ? bodyFrame(queue) : null
}
function InlineReplyBox({ disabled = false, autoFocus = false, onSubmit }) {
  const [text, setText] = useState('')
  const send = e => {
    e?.preventDefault?.()
    e?.stopPropagation?.()
    const trimmed = text.trim()
    if (!trimmed || disabled) return
    setText('')
    onSubmit?.(trimmed)
  }
  return jsxs('div', {
    'data-ask-reply-form': '',
    style: { display: 'flex', gap: 6, alignItems: 'center', minWidth: 0, flex: '1 1 auto' },
    children: [
      jsx('input', {
        type: 'text',
        'data-ask-reply-input': '',
        autoFocus,
        value: text,
        disabled,
        placeholder: 'Add a note to unblock & release…',
        onChange: e => setText(e.target.value),
        onKeyDown: e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent?.isComposing) {
            e.preventDefault()
            e.stopPropagation()
            send()
          }
        },
        style: {
          flex: '1 1 auto', minWidth: 0, font: 'inherit', fontSize: 12, color: 'var(--foreground)',
          background: 'transparent', border: '1px solid var(--border)', borderRadius: 6, padding: '4px 8px'
        }
      }),
      jsx('button', {
        type: 'button',
        'data-ask-reply-send': '',
        disabled: disabled || !text.trim(),
        onClick: send,
        style: { ...ghostBtn, minHeight: 24, fontSize: 11.5, padding: '2px 10px', whiteSpace: 'nowrap', cursor: disabled || !text.trim() ? 'default' : 'pointer' },
        children: 'Reply & Release'
      })
    ]
  })
}
function AskReplyDisclosure({ disabled = false, onSubmit }) {
  const [open, setOpen] = useState(false)
  if (!open) {
    return jsx('button', {
      type: 'button',
      'data-toggle-reply-note': '',
      disabled,
      onClick: e => { e.stopPropagation(); if (!disabled) setOpen(true) },
      style: { ...askLinkBtn, fontSize: 11.5, whiteSpace: 'nowrap', opacity: disabled ? 0.5 : 0.9, cursor: disabled ? 'default' : 'pointer' },
      children: 'Reply with note…'
    })
  }
  return jsxs('div', {
    'data-ask-reply-expanded': '',
    style: { flex: '1 1 100%', display: 'flex', gap: 6, alignItems: 'center', minWidth: 0, paddingTop: 2 },
    children: [
      jsx(InlineReplyBox, { disabled, autoFocus: true, onSubmit: text => { setOpen(false); onSubmit?.(text) } }),
      jsx('button', {
        type: 'button',
        'data-cancel-reply-note': '',
        onClick: e => { e.stopPropagation(); setOpen(false) },
        style: { ...askLinkBtn, fontSize: 11.5, color: 'var(--muted-foreground)', whiteSpace: 'nowrap' },
        children: 'Cancel'
      })
    ]
  })
}

const SLOW_CI_WAIT_S = 45 * 60
const OVERDUE_CI_WAIT_S = 2 * 3600

/** Format compact human duration (e.g. '17m', '1h 20m', '45s') for header wait countdowns. */
export function formatShortWait(secs) {
  const s = Math.max(0, Math.round(Number(secs) || 0))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60), rm = m % 60
  if (h < 24) return rm ? `${h}h ${rm}m` : `${h}h`
  const d = Math.floor(h / 24), rh = h % 24
  return rh ? `${d}d ${rh}h` : `${d}d`
}

/** Format wait_summary into display parts { prefix, target, timeText, overdue, moreCount, moreTitle, url, kind }. */
export function formatWaitSummary(ws, now) {
  if (!ws || typeof ws !== 'object' || !str(ws.label).trim()) return null
  const kind = str(ws.kind).toUpperCase() || 'UNKNOWN'
  const prefix = kind === 'READY' ? 'queued for' : 'on'
  let timeText = null, overdue = false, slow = false
  if (Number.isFinite(ws.eta_at) && ws.eta_at > 0) {
    const rem = ws.eta_at - now
    if (rem > 0) timeText = `${ws.eta_exact ? '' : '~'}${formatShortWait(rem)} left`
    else { timeText = `overdue +${formatShortWait(-rem)}`; overdue = true }
  } else if (Number.isFinite(ws.waiting_since) && ws.waiting_since > 0 && ws.waiting_since <= now) {
    const elapsed = now - ws.waiting_since
    timeText = `waiting ${formatShortWait(elapsed)}`
    if (['CI', 'PR', 'DEPLOY'].includes(kind)) {
      if (elapsed >= OVERDUE_CI_WAIT_S) overdue = true
      else if (elapsed >= SLOW_CI_WAIT_S) slow = true
    }
  }
  const moreCount = Number.isInteger(ws.more_count) && ws.more_count > 0 ? ws.more_count : 0
  const others = Array.isArray(ws.others) ? ws.others.filter(Boolean) : []
  const url = /^https?:\/\//.test(str(ws.url)) ? str(ws.url) : null
  return { kind, prefix, target: str(ws.label).trim(), timeText, overdue, slow, moreCount, moreTitle: others.length ? `Also waiting on: ${others.join(', ')}` : '', url }
}

/** Structural row health + live elapsed wait anomaly detection (never regexes prose). */
export function rowAnomaly(row, section, now, deferred = false, sidecarHealth = null) {
  const h = (row?.health && typeof row.health === 'object') ? row.health
    : (sidecarHealth && typeof sidecarHealth === 'object') ? sidecarHealth : {}
  const attempts = Array.isArray(h.attempts) ? h.attempts : []
  const recentEvents = Array.isArray(h.recent_events) ? h.recent_events : []
  const baseState = str(h.state) || 'ok'
  if (section === 'done') return { state: 'ok', label: null, severity: 'ok', attempts, recentEvents }
  if (baseState === 'looping') return { state: 'looping', label: str(h.label) || 'Looping', severity: 'error', attempts, recentEvents }
  if (baseState === 'quiet') return { state: 'quiet', label: str(h.label) || 'Quiet run', severity: 'warning', attempts, recentEvents }
  // `unknown` (an unread external job state) is a live structural wait, not a stall; older
  // backends still emit it, so it falls through to the structural checks below.
  if (baseState === 'stuck' || section === 'stuck' || row?.attention === 'triage_overdue') {
    if (row?.reason === 'unsuccessful_outcome') {
      const co = str(row?.completion_outcome).toLowerCase()
      const outcomeLabel = co === 'partial' ? 'Partial' : co === 'unverified' ? 'Unverified' : 'Failed'
      return { state: 'stuck', label: str(h.label) || outcomeLabel, severity: 'error', attempts, recentEvents }
    }
    return { state: 'stuck', label: str(h.label) || (row?.attention === 'triage_overdue' ? 'Overdue triage' : 'Stuck'), severity: 'error', attempts, recentEvents }
  }
  if (section === 'waiting' && !deferred && row?.evidence_state !== 'unknown' && row?.transitively_stuck === true) {
    return { state: 'warn', label: 'Blocked on stuck prerequisite', severity: 'warning', attempts, recentEvents }
  }
  const b = row?.blocker
  // Slow/overdue compares a known in-flight job with its history; an unread job state is no such evidence.
  const isExternalWait = section === 'waiting' && !deferred && b && !b.last_known && ['CI', 'PR', 'DEPLOY'].includes(b.kind)
    && ['running', 'queued'].includes(str(b.status?.word))
  if (isExternalWait && Number.isFinite(row.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now) {
    const waited = now - row.waiting_since
    const exp = Number.isFinite(row.wait_eta?.expected_s) && row.wait_eta.expected_s > 0 ? row.wait_eta.expected_s : null
    const overdueAt = exp ? Math.max(exp * 2, OVERDUE_CI_WAIT_S) : OVERDUE_CI_WAIT_S
    const slowAt = exp ? Math.max(exp * 1.5, SLOW_CI_WAIT_S) : SLOW_CI_WAIT_S
    const kindWord = b.kind === 'DEPLOY' ? 'deploy' : b.kind
    if (waited >= overdueAt) return { state: 'overdue', label: `Overdue ${kindWord}`, severity: 'error', attempts, recentEvents }
    if (waited >= slowAt) return { state: 'slow', label: `Slow ${kindWord}`, severity: 'warning', attempts, recentEvents }
  }
  return { state: 'ok', label: null, severity: 'ok', attempts, recentEvents }
}

/** Build a structured prompt asking the active session to inspect and resolve one card. */
export function buildResolvePrompt(row, { note = '', now = Date.now() / 1000, section = 'waiting' } = {}) {
  const title = plain(row?.title) || str(row?.id) || 'this task'
  const idPart = row?.id ? `card ${row.id} ("${title}")` : `"${title}"`
  const deferred = section === 'waiting' && isDeferredWait(row, now)
  const anom = rowAnomaly(row, section, now, deferred)
  const trimmedNote = str(note).trim()
  if (section === 'needs_you') {
    const askParts = []
    if (anom.label) askParts.push(anom.label)
    if (plain(row?.situation)) askParts.push(plain(row.situation))
    if (plain(row?.only_you) && plain(row.only_you) !== plain(row?.situation)) askParts.push(plain(row.only_you))
    const ctx = askParts.length ? ` — ${askParts.join(' · ')}` : ''
    return `Look at human-ask ${idPart}${ctx}. Check whether you or a worker can verify, unblock, or handle this directly without needing me; if so, resolve, release, or archive it now, and only re-ask via kanban_ask_human with concrete options if it genuinely requires my product/spend decision or physical device action.${trimmedNote ? `\n\nGuidance: ${trimmedNote}` : ''}`
  }
  const b = row?.blocker
  const waited = Number.isFinite(row?.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now
    ? formatClockText([{ timestamp: row.waiting_since, format: 'elapsed' }], now)
    : null
  const parts = []
  if (anom.label) parts.push(anom.label)
  if (waited) parts.push(`waiting ${waited}`)
  if (b?.target?.label) parts.push(`on ${b.kind} ${b.target.label}${b.status?.word ? ` (${b.status.word})` : ''}`)
  else if (row?.detail) parts.push(str(row.detail))
  const ctx = parts.length ? ` — ${parts.join(', ')}` : ''
  return `Look at ${idPart}${ctx}. Inspect its recent runs, events, and blocker, figure out why it isn't progressing, and do what you think is best (unblock, adjust scope, fix, or archive; only ask me if it needs a genuine product or spend decision).${trimmedNote ? `\n\nGuidance: ${trimmedNote}` : ''}`
}
/** Build a structured prompt asking the active session to inspect and resolve multiple stalled/looping cards. */
export function buildBatchResolvePrompt(rows, { now = Date.now() / 1000 } = {}) {
  const list = rows.map(({ row, section }) => {
    const title = plain(row?.title) || str(row?.id)
    const anom = rowAnomaly(row, section, now, section === 'waiting' && isDeferredWait(row, now))
    const waited = Number.isFinite(row?.waiting_since) && row.waiting_since > 0 && row.waiting_since <= now
      ? formatClockText([{ timestamp: row.waiting_since, format: 'elapsed' }], now)
      : null
    const tag = [anom.label, waited ? `waiting ${waited}` : null].filter(Boolean).join(', ')
    return `• ${row?.id ? `${row.id}: ` : ''}"${title}"${tag ? ` (${tag})` : ''}`
  }).join('\n')
  return `Look at these ${rows.length} stalled/looping cards in this session:\n${list}\n\nInspect each one's runs, events, and blockers, figure out what's stuck or looping, and do what you think is best to get the session moving again (unblock, adjust, fix, or archive duplicates; only ask me if something needs a genuine product or spend decision).`
}
async function sendResolveToSession(sessionId, prompt) {
  if (!sessionId || !prompt) return null
  try {
    const sent = host.composer?.submit?.(sessionId, prompt)
    if (sent) return 'submitted'
  } catch {}
  try {
    if (typeof host.composer?.setDraft === 'function') {
      await host.composer.setDraft(sessionId, prompt)
      host.composer?.focus?.(sessionId)
      host.notify?.({ kind: 'info', message: 'Prompt placed in composer — press Enter to send.' })
      return 'drafted'
    }
  } catch (e) {
    host.notify?.({ kind: 'error', message: `Could not hand off to session: ${e?.message || e}` })
  }
  return null
}
const aiDiamondSvg = () => jsx('svg', {
  width: 13, height: 13, viewBox: '0 0 16 16', fill: 'currentColor', 'aria-hidden': true,
  children: jsx('path', { d: 'M8 1.2L9.8 6.2L14.8 8L9.8 9.8L8 14.8L6.2 9.8L1.2 8L6.2 6.2L8 1.2Z' })
})
function formatEventClock(ts) {
  if (!Number.isFinite(ts) || ts <= 0) return ''
  try {
    const d = new Date(ts * 1000)
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  } catch { return '' }
}
/** Optional 1-line guidance input + Resolve in session submit button (no nested <form>). */
function ResolveNoteBox({ resolving, onResolve }) {
  const [note, setNote] = useState('')
  const submit = () => {
    if (resolving) return
    onResolve(note.trim())
    setNote('')
  }
  return jsxs('div', {
    'data-resolve-note-box': '',
    onClick: e => e.stopPropagation(),
    style: { display: 'flex', gap: 6, alignItems: 'center', marginTop: 6, flexWrap: 'wrap' },
    children: [
      jsx('input', {
        type: 'text', value: note, disabled: resolving,
        placeholder: 'Optional note for the session (or leave blank to let it decide)…',
        'aria-label': 'Optional guidance for Resolve in session',
        onChange: e => setNote(e.target.value),
        onKeyDown: e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); e.stopPropagation(); submit() } },
        style: {
          flex: '1 1 200px', minWidth: 0, padding: '4px 8px', borderRadius: 6, fontSize: 11.5,
          border: '1px solid var(--border)', background: 'var(--background, transparent)',
          color: 'var(--foreground)', font: 'inherit'
        }
      }),
      jsxs('button', {
        type: 'button', disabled: resolving, onClick: submit,
        'data-drawer-resolve': '',
        style: {
          ...ghostBtn, minHeight: 24, fontSize: 11.5, padding: '2px 10px',
          display: 'inline-flex', alignItems: 'center', gap: 5,
          borderColor: ACCENT_FILL, background: resolving ? 'transparent' : ACCENT_FILL,
          color: resolving ? ACCENT_TEXT : '#fff', fontWeight: 600,
          cursor: resolving ? 'default' : 'pointer', opacity: resolving ? 0.75 : 1
        },
        children: [aiDiamondSvg(), jsx('span', { children: resolving ? 'Resolving in session…' : 'Resolve in session' })]
      })
    ]
  })
}
export function detectSessionLane(model, currentSession = null) {
  const fromHeader = str(model?.header?.lane).trim()
  if (fromHeader) return fromHeader
  for (const [section] of MODEL_SECTIONS) {
    const rows = model?.sections?.[section]
    if (!Array.isArray(rows)) continue
    for (const row of rows) {
      const lane = str(row?.lane || row?.metadata?.lane || row?.context?.lane).trim()
      if (lane) return lane
    }
  }
  const sid = str(currentSession || model?.session_id || '').trim()
  if (sid.startsWith('project_inbox_')) return sid.slice('project_inbox_'.length)
  return ''
}
// All operator requests stay on the focused/qualified Desktop gateway; CP credentials never enter the renderer.
const panelApi = (path, panel, opts = {}) => modelApi(`/api/plugins/session-panel/${path}`, {
  connectionId: panel?.connectionId, profile: panel?.profile || 'default', ...opts
})
/** IPC errors may wrap a JSON HTTP detail in a message string. Keep the useful conflict text. */
export function panelErrorMessage(error) {
  let message = String(error?.message || error).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
  let detail = error?.detail || error?.body?.detail
  if (!detail) {
    const start = message.indexOf('{')
    if (start >= 0) { try { const parsed = JSON.parse(message.slice(start)); detail = parsed.detail || parsed } catch {} }
  }
  if (typeof detail === 'string') message = detail
  else if (detail && typeof detail === 'object') message = detail.message || detail.reason || detail.error || detail.code || message
  if (/card_running_locked/.test(`${message} ${detail?.code || ''} ${detail?.error || ''}`)) {
    return 'This card is running and cannot be changed here. Use Send Directive to guide the running worker.'
  }
  return String(message)
}
export function readLaneControl(lane, panel = panelRoute()) {
  return panelApi(`lane-control?lane=${encodeURIComponent(lane)}`, panel, { method: 'GET' })
}
export function updateLaneControl(lane, action, expected_epoch, reason = '', panel = panelRoute()) {
  if (!lane || !['pause', 'resume'].includes(action) || !Number.isSafeInteger(expected_epoch) || expected_epoch < 0) throw Error('Refresh lane state before changing it.')
  return panelApi('lane-control', panel, { method: 'POST', body: { lane, action, expected_epoch, reason } })
}
const knownLane = (value, lane) => value?.name === lane && typeof value.paused === 'boolean' && Number.isSafeInteger(value.pause_epoch) && value.pause_epoch >= 0
/** Keyed by route + lane at the call site: late reads/writes never paint another owner. */
export function LaneControl({ lane, panel }) {
  const [value, setValue] = useState(null), [error, setError] = useState(''), [pending, setPending] = useState(false)
  const [guard] = useState(() => ({ active: false, reading: false, writing: false }))
  const read = async () => {
    if (guard.reading || guard.writing) return
    guard.reading = true
    try {
      const result = await readLaneControl(lane, panel)
      if (!knownLane(result?.lane, lane)) throw Error('Lane state unavailable. Refresh before changing it.')
      if (guard.active) setValue(result.lane)
    } catch (e) {
      if (guard.active) { setValue(null); setError(panelErrorMessage(e)) }
    } finally { guard.reading = false }
  }
  useEffect(() => {
    guard.active = true
    void read()
    const timer = setInterval(() => { if (typeof document === 'undefined' || !document.hidden) void read() }, 30_000)
    return () => { guard.active = false; clearInterval(timer) }
  }, [])
  const change = async () => {
    if (guard.writing || guard.reading || !knownLane(value, lane)) return
    guard.writing = true; setPending(true); setError('')
    try {
      const result = await updateLaneControl(lane, value.paused ? 'resume' : 'pause', value.pause_epoch, '', panel)
      if (!knownLane(result?.lane, lane)) throw Error('Lane update outcome unknown. Refresh before changing it again.')
      if (guard.active) setValue(result.lane)
    } catch (e) {
      const message = panelErrorMessage(e)
      const stale = /stale_pause_epoch/.test(`${message} ${e?.message || ''} ${e?.detail?.code || ''} ${e?.detail?.error || ''}`)
      if (guard.active) {
        setValue(null)
        setError(stale ? 'Lane changed elsewhere. Refreshing current state; click again to apply your choice.' : message)
      }
      // Read-only recovery, never repeat a POST (including ambiguous transport failures).
      guard.writing = false
      if (stale && guard.active) await read()
    } finally { guard.writing = false; if (guard.active) setPending(false) }
  }
  return jsxs('span', { 'data-lane-control': lane, style: { display: 'inline-flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }, children: [
    value?.paused && jsx('span', { 'data-lane-paused': '', title: value.pause_reason || `${lane} is paused`, style: pill(SECTION_COLOR.waiting), children: 'Paused' }),
    jsx('button', { type: 'button', 'data-lane-toggle': '', disabled: pending || !knownLane(value, lane), onClick: change,
      title: `Control dispatch for lane ${lane}`, style: { ...ghostBtn, fontSize: 11, padding: '1px 6px' }, children: pending ? 'Updating…' : value?.paused ? 'Resume Lane' : 'Pause Lane' }),
    error && jsx('span', { role: 'alert', 'data-lane-error': '', style: { fontSize: 11, color: ALERT_TEXT }, children: error }),
    error && jsx('button', { type: 'button', disabled: pending, onClick: () => { setError(''); void read() }, style: { ...ghostBtn, fontSize: 11 }, children: 'Refresh lane' })
  ] })
}
export function directiveRoute(row, panel = panelRoute()) {
  const target = (row.actions || []).find(a => a.kind === 'open_card')?.target
    || (row.actions || []).find(a => a.target?.id)?.target
  const gateway = target?.gateway || row.gateway
  const connectionId = gateway && String(gateway).toLowerCase() !== 'aurora' ? connectionForHubGateway(gateway) : panel?.connectionId
  if (!connectionId) throw Error('Card owner connection unavailable.')
  return { connectionId, profile: target?.profile || row.profile || panel?.profile || 'default', session: panel?.session }
}
export function sendCardDirective(row, body, panel = panelRoute()) {
  const card_id = row.card_id || row.id
  if (!card_id || !str(body).trim()) throw Error('A card and nonempty directive are required.')
  const route = directiveRoute(row, panel)
  return panelApi('directive', route, { method: 'POST', body: { card_id, body: str(body).trim(), ...(route.session ? { session: route.session } : {}) } })
}
export function DirectiveComposer({ row, panel }) {
  const [open, setOpen] = useState(false), [draft, setDraft] = useState(''), [pending, setPending] = useState(false)
  const [message, setMessage] = useState(''), [guard] = useState(() => ({ pending: false, active: true }))
  useEffect(() => { guard.active = true; return () => { guard.active = false } }, [])
  const submit = async () => {
    if (guard.pending || !draft.trim()) return
    guard.pending = true; setPending(true); setMessage('')
    try {
      const result = await sendCardDirective(row, draft, panel)
      if (!result?.directive) throw Error('No directive receipt received; outcome unknown.')
      if (guard.active) { setDraft(''); setMessage('Directive sent; awaiting worker acknowledgement.'); void feedReconcile(panel) }
    } catch (e) {
      if (guard.active) setMessage(`${panelErrorMessage(e)} Draft kept. Check the card before sending again if the outcome is unknown.`)
    } finally { guard.pending = false; if (guard.active) setPending(false) }
  }
  return jsxs('div', { 'data-directive-composer': row.id, onClick: e => e.stopPropagation(), style: { marginTop: 3, fontSize: 11, display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }, children: [
    jsx('button', { type: 'button', 'data-directive-open': '', disabled: pending, onClick: () => setOpen(v => !v), 'aria-expanded': open, style: { ...askLinkBtn, fontSize: 11 }, children: 'Send Directive' }),
    open && jsx('input', { 'data-directive-input': '', 'aria-label': `Directive for ${row.id}`, value: draft, disabled: pending, placeholder: 'Guide the running worker…',
      onChange: e => setDraft(e.target.value), onKeyDown: e => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); void submit() } },
      style: { flex: '1 1 160px', minWidth: 0, border: '1px solid var(--border)', borderRadius: 4, background: 'transparent', color: 'var(--foreground)', padding: '2px 6px', font: 'inherit' } }),
    open && jsx('button', { type: 'button', 'data-directive-send': '', disabled: pending || !draft.trim(), onClick: submit, style: { ...ghostBtn, fontSize: 11 }, children: pending ? 'Sending…' : 'Send' }),
    message && jsx('span', { role: 'status', 'data-directive-result': '', children: message })
  ] })
}

export async function submitSessionIdea({ lane = '', title = '', priority = 'P2' } = {}, panel = panelRoute()) {
  const cleanTitle = str(title).trim()
  if (!cleanTitle) return false
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (typeof bridge !== 'function') return false
  try {
    await bridge({
      path: '/api/plugins/inbox/loops/idea',
      connectionId: panel?.connectionId,
      profile: str(panel?.profile || 'default'),
      method: 'POST',
      timeoutMs: 15_000,
      body: { lane: str(lane).trim() || undefined, title: cleanTitle, priority }
    })
    host.notify?.({ kind: 'info', message: `Idea recorded${lane ? ` for ${lane}` : ''}.` })
    return true
  } catch (e) {
    host.notify?.({ kind: 'error', message: `Couldn’t record idea: ${e?.message || e}` })
    return false
  }
}

export function renderModel(model, { onChoose, onReply, onRetry, onAction, onResolve, onResolveBatch, onOpenLoop = null, onAddIdea = null, operatorRoute = null, panelHealth = null, expandedKeys = null, onToggleExpand = null, resolvingKeys = null, filterMode = 'all', onFilterChange = null, decisionStatus = () => null, onCheck, collapsed = false, onToggle, now = Date.now() / 1000, vouched = null, currentSession = null, companion = null } = {}) {
  if (!validModel(model)) return companionFrame(companion)
  model = expireNativeWaits(expireDiagnostics(model, now), now, vouched)
  // Spec: hidden when there is neither open work nor finished history.
  if (!MODEL_SECTIONS.some(([section]) => model.sections[section].length)) return companionFrame(companion)
  // Asks this render actually draws with their options (exact owner/request/revision), for the companion.
  const drawn = {}
  const freshness = modelFreshness(model, { now, vouched })
  const status = freshness.stale ? null : model.header.status
  const hasHeader = status || model.header.source === 'derived'
  const state = !freshness.stale && hasHeader ? str(model.header.state) : 'unknown'
  // Vouch exclusion/TTL expiry remove current trust, not the last backend-authored state.
  // This is historical display only: effective state/stripe stay unknown/neutral. Never
  // describe a missing or future source clock as a successful sync (including "0s ago").
  const dated = Number.isFinite(freshness.age) && freshness.age >= 0 && model.freshness?.computed_at > 0
  const lastSeen = freshness.stale && dated && model.header.source && str(model.header.state) && model.header.state !== 'unknown'
  const ageText = dated ? formatClockText([{ timestamp: model.freshness.computed_at, format: 'elapsed' }], now) : null
  const structuredWaiting = model.sections.waiting.some(row => row.blocker)
  const label = freshness.stale
    ? structuredWaiting ? lastSeen ? str(model.header.label) || model.header.state : 'status unknown (stale)' : lastSeen ? `${str(model.header.label) || model.header.state} · synced ${ageText} ago` : `status unknown (stale${ageText === null ? '' : ` · ${ageText} old`})`
    : hasHeader ? str(model.header.label) || state : 'unknown'
  const stripe = freshness.stale ? 'none' : model.header.attention === 'triage_overdue' ? 'stuck' : status?.presentation?.stripe || 'attention'
  // Presentation palette only: no local activity/count/kind classification.
  const statusColor = { done: 'var(--color-emerald-500)', stuck: 'var(--color-red-500)', attention: 'var(--color-amber-500)',
    blocked: 'var(--color-zinc-400)', waiting: hasHeader && model.header.wait_kind ? waitColor(model.header) : 'var(--color-zinc-400)', none: 'var(--muted-foreground)' }[stripe]
  const details = row => row.details?.length > 0 && jsxs('details', { 'data-ask-details': '', style: { ...modelSmall, ...muted, flex: 1, minWidth: 0 }, children: [
    jsx('summary', { style: { fontSize: 11.5 }, children: 'Details' }),
    ...row.details.map((text, i) => jsx('div', { style: { whiteSpace: 'pre-wrap', marginTop: 4, fontSize: 11.5 }, children: text }, i))
  ] })
  // A line row's own card opens by double-clicking its state square, so its links skip that action.
  const ownCard = row => row.actions.find(action => action.kind === 'open_card' && str(action.target?.id) === str(row.id))
  // Card/dependency/session opens live in the row's right-click menu (rowMenuItems); only an ask row keeps its own
  // Open card button, and web links (CI, PR) stay buttons.
  const openLinks = (row, ...skip) => row.actions.filter(action => !skip.includes(action) && ((action.kind === 'open_card' && action === ownCard(row)) || (action.kind === 'open_working_session' && str(action.target?.id)) || (action.kind === 'open_url' && /^https?:\/\//.test(str(action.url))))).map((action, i) => jsx('button', { type: 'button', 'data-open-card': action.kind === 'open_card' ? '' : undefined, 'data-open-working-session': action.kind === 'open_working_session' ? '' : undefined, 'data-open-url': action.kind === 'open_url' ? '' : undefined,
    style: { ...askLinkBtn, fontSize: 11.5, whiteSpace: 'nowrap', cursor: onAction ? 'pointer' : 'default' }, disabled: !onAction, onClick: () => onAction?.(row, action), children: action.label }, `open${i}`))
  // Right-click menu: Open session / Open card / Open dependency. Absent SDK menu (older host) = no menu.
  const withMenu = (row, element) => {
    const { ContextMenu, ContextMenuTrigger, ContextMenuContent, ContextMenuItem } = sdk
    if (!onAction || !ContextMenu || !ContextMenuTrigger || !ContextMenuContent || !ContextMenuItem) return element
    const items = rowMenuItems(row, currentSession)
    if (!items.some(item => item.action)) return element
    return jsxs(ContextMenu, { children: [
      jsx(ContextMenuTrigger, { asChild: true, children: element }),
      jsx(ContextMenuContent, { 'data-row-menu': row.key, children: items.map(item => jsx(ContextMenuItem, {
        'data-row-menu-item': item.key, disabled: !item.action, onSelect: () => item.action && onAction(row, item.action), children: item.label }, item.key)) })
    ] }, row.key)
  }
  // Non-terminal blocked / red / stopped cards always expose direct Release & Archive overrides.
  const isBlockedOrStoppedCard = (row, section) => {
    if (section === 'done' || !str(row?.id)) return false
    const st = str(row.status)
    return (row.source === 'card' || row.kind === 'card' || row.kind === 'overdue') && (
      section === 'stuck' || section === 'needs_you' || st === 'blocked' || st === 'triage' || st === 'scheduled'
      || row.attention === 'triage_overdue' || row.kind === 'overdue'
    )
  }
  const isFinishedOutcomeCard = row => str(row?.status) === 'done' || row?.reason === 'unsuccessful_outcome'
  const cardTarget = row => ownCard(row)?.target || row.actions?.find(a => a.target?.id)?.target || { id: row.id, gateway: row.gateway, profile: row.profile, board: row.board }
  const operatorButtons = (row, section) => {
    if (!onAction || !isBlockedOrStoppedCard(row, section)) return []
    const target = cardTarget(row)
    if (isFinishedOutcomeCard(row)) {
      return [
        jsx('button', { type: 'button', 'data-operator-dismiss': row.id,
          title: 'Mark this completed card outcome as resolved/acknowledged',
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
          onClick: () => onAction(row, { kind: 'operator_dismiss_outcome', target }), children: 'Dismiss' }, 'op-dismiss'),
        jsx('button', { type: 'button', 'data-operator-archive': row.id,
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
          onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' }, 'op-archive'),
      ]
    }
    return [
      jsx('button', { type: 'button', 'data-operator-release': row.id,
        style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
        onClick: () => onAction(row, { kind: 'operator_release', target }), children: 'Release' }, 'op-release'),
      jsx('button', { type: 'button', 'data-operator-archive': row.id,
        style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
        onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' }, 'op-archive'),
    ]
  }
  const rowHealthFor = row => panelHealth?.rows?.[row?.key] || null
  const isExpanded = key => !!(expandedKeys && (typeof expandedKeys.has === 'function' ? expandedKeys.has(key) : expandedKeys.includes?.(key)))
  const isResolving = key => !!(resolvingKeys && (typeof resolvingKeys.has === 'function' ? resolvingKeys.has(key) : resolvingKeys.includes?.(key)))

  const handleRowToggle = key => {
    if (!onToggleExpand) return
    if (typeof window !== 'undefined' && window.getSelection?.()?.toString()) return
    onToggleExpand(key)
  }

  const resolveDiamondBtn = (row, section, anom) => {
    if (section === 'done' || !onResolve) return null
    const resolving = isResolving(row.key)
    const urgent = anom.state !== 'ok' || section === 'stuck' || section === 'needs_you'
    return jsx('button', {
      type: 'button',
      'data-resolve-in-session': row.id || row.key,
      ...(resolving ? { 'data-resolving': '' } : {}),
      disabled: resolving,
      title: resolving ? 'Resolving in session…' : 'Resolve in session — ask this session to inspect this card and do what it thinks is best',
      'aria-label': resolving ? 'Resolving in session' : 'Resolve in session',
      onClick: e => { e.stopPropagation(); onResolve(row, { section, note: '' }) },
      style: {
        width: 22, height: 22, padding: 0, borderRadius: 5, border: 0, flex: 'none',
        display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        background: resolving || urgent ? `color-mix(in srgb, ${ACCENT_FILL} 12%, transparent)` : 'transparent',
        color: resolving || urgent ? ACCENT_TEXT : 'var(--muted-foreground)',
        cursor: resolving ? 'default' : 'pointer', transition: 'background 120ms, color 120ms'
      },
      children: aiDiamondSvg()
    })
  }

  const healthBadges = (row, anom) => {
    const resolving = isResolving(row.key)
    const badges = []
    if (resolving) {
      badges.push(jsx('span', {
        'data-resolving-badge': '',
        style: { fontSize: 10, fontWeight: 600, color: ACCENT_TEXT, border: `1px solid color-mix(in srgb, ${ACCENT_FILL} 45%, transparent)`, background: `color-mix(in srgb, ${ACCENT_FILL} 10%, transparent)`, borderRadius: 3, padding: '0 5px', whiteSpace: 'nowrap' },
        children: 'Resolving in session…'
      }, 'resolving'))
    } else if (anom.label && anom.state !== 'ok') {
      const col = anom.severity === 'error' ? ALERT_TEXT : SECTION_COLOR.waiting
      const glyph = anom.state === 'looping' ? '↻ ' : '⚠ '
      badges.push(jsx('span', {
        'data-health-badge': anom.state,
        style: { fontSize: 10, fontWeight: 600, color: col, border: `1px solid color-mix(in srgb, ${col} 50%, transparent)`, background: `color-mix(in srgb, ${col} 10%, transparent)`, borderRadius: 3, padding: '0 5px', whiteSpace: 'nowrap' },
        children: `${glyph}${anom.label}`
      }, 'health'))
    }
    if (row.transitively_stuck === true && anom.state === 'warn') {
      for (const root of Array.isArray(row.stuck_roots) ? row.stuck_roots : []) {
        if (!root?.id || !Number.isInteger(root.waiting_count) || root.waiting_count < 1) continue
        badges.push(jsx('span', {
          'data-stuck-root': root.id,
          title: 'Distinct waiting cards in this panel snapshot; not a global total',
          style: { color: SECTION_COLOR.waiting, fontSize: 10, whiteSpace: 'normal' },
          children: `${root.waiting_count} waiting behind ${root.id} (this panel)`
        }, `root:${root.gateway}:${root.profile}:${root.board}:${root.id}`))
      }
    }
    if (anom.attempts.length > 1) {
      badges.push(jsx('span', {
        'data-attempt-sparkline': '',
        title: `Recent attempts (${anom.attempts.length}): ${anom.attempts.join(', ')}`,
        style: { display: 'inline-flex', alignItems: 'center', gap: 2, padding: '2px 4px', borderRadius: 3, border: '1px solid var(--border)', flex: 'none' },
        children: anom.attempts.map((a, i) => jsx('span', {
          'aria-hidden': true,
          style: { width: 4, height: 8, borderRadius: 1, background: a === 'fail' ? ALERT_TEXT : a === 'warn' ? SECTION_COLOR.waiting : a === 'ok' ? SECTION_COLOR.ready : DELIVERY_COLOR }
        }, i))
      }, 'spark'))
    }
    return badges
  }

  const askRow = (row, hidden = false) => {
    const bound = boundAsk(row)
    if (bound && !hidden) drawn[bound] = row.request_revision
    const status = decisionStatus(row)
    const auroraAction = (row.actions || []).find(isAuroraAction)
    const enabled = option => !!onChoose && !!option.choice_id && !status?.locked && (
      (!!auroraAction && !!(auroraAction.ask_id || auroraAction.card_id || row.ask_id || row.card_id || row.request_id))
      || (!!row.request_id && row.actions.some(a => a.kind === 'decide' && a.owner && a.request_id === row.request_id && a.revision === row.request_revision))
    )
    const decision = row.options.length > 0
    const canReply = !!onReply && !!auroraAction && !status?.locked && !!(auroraAction.ask_id || auroraAction.card_id || row.ask_id || row.card_id || row.request_id)
    const fallbackOps = !decision ? operatorButtons(row, 'needs_you') : []
    const links = openLinks(row)
    const askSection = row.kind === 'overdue' ? 'stuck' : 'needs_you'
    const askAnom = rowAnomaly(row, askSection, now, false, rowHealthFor(row))
    const askDiamond = resolveDiamondBtn(row, 'needs_you', askAnom)
    const askBadges = healthBadges(row, askAnom)
    const rawAskKind = str(row.ask_kind).toLowerCase()
    const askBadgeLabel = row.kind === 'overdue'
      ? 'Parked too long · decide'
      : ['approval', 'pr_approval'].includes(rawAskKind)
        ? 'APPROVAL'
        : (rawAskKind === 'decision' || (decision && !['action', 'physical_step', 'user_terminal'].includes(rawAskKind)))
          ? 'DECISION'
          : 'ACTION NEEDED'
    const showOnlyYou = !!row.only_you && plain(row.only_you) !== plain(row.situation)
    const hasFooter = !!(row.details?.length > 0 || canReply || fallbackOps.length > 0 || links.length > 0)
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-ask-row': row.source, 'data-ask-binding': bound || undefined,
      style: { border: '1px solid var(--border)', borderLeft: `3px solid ${SECTION_COLOR.needs_you}`, borderRadius: 8, padding: '8px 10px', marginBottom: 6, minWidth: 0, display: 'grid', gap: 6, background: 'color-mix(in srgb, var(--card, transparent) 50%, transparent)' }, children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, flexWrap: 'wrap' }, children: [
        jsx('span', { 'data-ask-kind': '', style: { fontSize: 10, fontWeight: 700, letterSpacing: 0.45, textTransform: 'uppercase', color: ALERT_TEXT, border: `1px solid color-mix(in srgb, ${ALERT_TEXT} 45%, transparent)`, background: `color-mix(in srgb, ${ALERT_TEXT} 10%, transparent)`, borderRadius: 999, padding: '1px 7px', whiteSpace: 'nowrap' }, children: askBadgeLabel }),
        ...askBadges,
        jsxs('span', { style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 }, children: [
          row.id && (row.source === 'card' && ownCard(row) && onAction
            ? jsx('button', { type: 'button', 'data-ask-card': '', 'data-card-link': '', title: 'Open card', onClick: () => onAction(row, ownCard(row)), style: { ...askLinkBtn, fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.id })
            : jsx('span', { 'data-ask-card': '', style: { ...muted, fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.source === 'card' ? row.id : 'question' })),
          askDiamond
        ] })
      ] }),
      jsx('strong', { 'data-ask-title': '', style: { fontWeight: 600, fontSize: 13.5, lineHeight: 1.35, overflowWrap: 'anywhere' }, children: plain(row.title) || row.id }),
      row.detail && jsx('div', { style: { ...modelSmall, ...muted }, children: row.detail }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text }),
      row.situation && jsx('div', { 'data-ask-situation': '', title: row.situation, style: { ...modelSmall, fontSize: 12, lineHeight: 1.45, ...clamp(3) }, children: row.situation }),
      showOnlyYou && jsx('div', { 'data-ask-only-you': '', style: { fontSize: 11.5, lineHeight: 1.4, color: 'var(--muted-foreground)', padding: '3px 7px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)', overflowWrap: 'anywhere' }, children: row.only_you }),
      decision && jsx('div', { 'data-ask-options': '', style: { display: 'grid', gap: 5 }, children: row.options.map(option => {
        const rec = !!option.recommended, on = enabled(option)
        return jsxs('button', { type: 'button', 'data-choice-letter': option.letter, ...(rec ? { 'data-recommended-row': '' } : {}), disabled: !on,
          'aria-label': `Choose option ${option.letter}: ${option.name}`, onClick: () => onChoose?.(row, option),
          style: { textAlign: 'left', font: 'inherit', color: 'inherit', border: `1px solid ${rec ? ACCENT_FILL : 'var(--border)'}`, borderRadius: 6, padding: '6px 9px',
            background: rec ? `color-mix(in srgb, ${ACCENT_FILL} 9%, transparent)` : 'transparent', display: 'grid', gridTemplateColumns: '20px minmax(0,1fr) auto', columnGap: 8, alignItems: 'center', cursor: on ? 'pointer' : 'default', minWidth: 0 }, children: [
          jsx('span', { 'data-option-badge': '', 'aria-hidden': true, style: { width: 20, height: 20, borderRadius: 999, display: 'grid', placeItems: 'center', fontSize: 11, fontWeight: 700, background: rec ? ACCENT_FILL : 'color-mix(in srgb, var(--foreground) 12%, transparent)', color: rec ? '#fff' : 'var(--foreground)' }, children: option.letter }),
          jsxs('span', { style: { minWidth: 0 }, children: [
            jsxs('span', { style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }, children: [
              jsx('strong', { 'data-option-label': '', style: { fontWeight: 600, fontSize: 12.5 }, children: option.name }),
              option.cost_estimate && jsx('span', { 'data-option-cost': '', style: pill('var(--muted-foreground)'), children: option.cost_estimate }),
              rec && jsx('span', { style: pill(ACCENT_TEXT), children: 'Recommended' })
            ] }),
            jsx('span', { 'data-option-detail': '', title: option.detail || undefined, style: { display: option.detail ? 'block' : 'none', fontSize: 11.5, lineHeight: 1.4, marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: 'var(--muted-foreground)' }, children: option.detail }),
            rec && option.reason && jsx('span', { 'data-option-reason': '', style: { display: 'block', fontSize: 11.5, lineHeight: 1.4, marginTop: 2, color: ACCENT_TEXT }, children: `Why: ${option.reason}` })
          ] }),
          jsx('span', { 'aria-hidden': true, style: { ...ghostBtn, minHeight: 23, padding: '1px 8px', fontSize: 11.5, alignSelf: 'center', display: 'inline-flex', alignItems: 'center', ...(rec ? { background: ACCENT_FILL, borderColor: ACCENT_FILL, color: '#fff', fontWeight: 600 } : {}) }, children: `Choose ${option.letter}` })
        ] }, option.letter)
      }) }),
      row.source === 'card' && !row.request_id && !auroraAction && decision && jsx('div', { role: 'status', style: { ...muted, fontSize: 11 }, children: 'Answer unavailable until the exact owner ask is mirrored. Open the card for details.' }),
      status?.text && jsx('div', { role: 'status', style: { ...modelSmall, color: status.locked ? 'var(--foreground)' : ALERT_TEXT }, children: status.text }),
      status?.locked && (onCheck || (status.auroraRetry && onRetry)) && jsxs('div', { style: { display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }, children: [
        status.auroraRetry && onRetry && jsx('button', { type: 'button', 'data-retry-aurora': '', style: { ...ghostBtn, cursor: 'pointer' }, onClick: () => onRetry(row), children: 'Retry safely' }),
        onCheck && jsx('button', { type: 'button', style: { ...ghostBtn, cursor: 'pointer' }, onClick: () => onCheck(row), children: status.retry ? 'Retry decision' : 'Check status' })
      ] }),
      hasFooter && jsxs('div', { 'data-ask-footer': '', style: { display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flexWrap: 'wrap', paddingTop: 1 }, children: [
        details(row),
        canReply && jsx(AskReplyDisclosure, { disabled: !!status?.locked, onSubmit: text => onReply(row, text) }),
        ...fallbackOps,
        ...links
      ] })
    ] }, row.key))
  }

  const rowDrawer = (row, section, anom) => {
    if (!isExpanded(row.key) || section === 'done') return null
    const own = ownCard(row)
    const b = row.blocker
    const url = /^https?:\/\//.test(str(b?.url)) ? b.url : (row.actions || []).find(a => a.kind === 'open_url' && /^https?:\/\//.test(str(a.url)))?.url || null
    const directlyDeferred = section === 'waiting' && isDirectlyDeferred(row, now)
    const canActCard = !!onAction && !!str(row?.id) && (row.source === 'card' || row.kind === 'card' || row.kind === 'overdue' || !!own)
    const target = cardTarget(row)
    return jsxs('div', {
      'data-row-drawer': row.key,
      onClick: e => e.stopPropagation(),
      style: {
        margin: '2px 4px 6px 20px', padding: '8px 10px', borderRadius: 6,
        border: '1px solid var(--border)', background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
        fontSize: 11.5, display: 'grid', gap: 6
      },
      children: [
        anom.recentEvents.length > 0 && jsxs('div', { style: { display: 'grid', gap: 3 }, children: [
          jsx('div', { style: { fontSize: 10.5, fontWeight: 600, textTransform: 'uppercase', letterSpacing: 0.4, ...muted }, children: 'Recent events' }),
          ...anom.recentEvents.map((ev, i) => jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 6, minWidth: 0 }, children: [
            ev.at && jsx('span', { style: { fontFamily: 'var(--font-mono, ui-monospace, monospace)', fontSize: 10.5, ...muted, flex: 'none' }, children: formatEventClock(ev.at) }),
            jsx('span', { 'aria-hidden': true, style: { width: 5, height: 5, borderRadius: '50%', flex: 'none', alignSelf: 'center', background: ev.kind === 'warn' ? SECTION_COLOR.waiting : ev.kind === 'ok' ? SECTION_COLOR.ready : 'var(--muted-foreground)' } }),
            jsx('span', { style: { minWidth: 0, overflowWrap: 'anywhere' }, children: ev.summary })
          ] }, i))
        ] }),
        onResolve && jsx(ResolveNoteBox, {
          resolving: isResolving(row.key),
          onResolve: note => onResolve(row, { section, note })
        }),
        jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', paddingTop: 2 }, children: [
          canActCard && isFinishedOutcomeCard(row) && jsx('button', { type: 'button', 'data-drawer-dismiss': row.id,
            title: 'Mark this completed card outcome as resolved/acknowledged',
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, { kind: 'operator_dismiss_outcome', target }), children: 'Dismiss' }),
          canActCard && !isFinishedOutcomeCard(row) && directlyDeferred && jsx('button', { type: 'button', 'data-drawer-undefer': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', borderColor: SECTION_COLOR.waiting, color: SECTION_COLOR.waiting },
            onClick: () => onAction(row, { kind: 'operator_undefer', target }), children: 'Undefer' }),
          canActCard && !isFinishedOutcomeCard(row) && !directlyDeferred && jsx('button', { type: 'button', 'data-drawer-release': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, { kind: 'operator_release', target }), children: 'Release to ready' }),
          url && onAction && jsx('button', { type: 'button', 'data-drawer-open-url': '',
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', color: askLinkBtn.color },
            onClick: () => onAction(row, { kind: 'open_url', url, label: 'Open blocker' }), children: `Open ${b?.kind || 'link'} ↗` }),
          own && onAction && jsx('button', { type: 'button', 'data-drawer-open-card': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, own), children: 'Open card' }),
          canActCard && jsx('button', { type: 'button', 'data-drawer-archive': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', marginLeft: 'auto', borderColor: `color-mix(in srgb, ${ALERT_TEXT} 45%, transparent)`, color: ALERT_TEXT },
            onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' })
        ] })
      ]
    })
  }

  // Structured waits never parse the compatibility prose; it remains available in the tooltip.
  const waitingRow = (row, isNestedChild = false) => {
    const b = row.blocker, own = ownCard(row), title = plain(row.title) || row.id
    const historical = !!b.last_known
    const displayNow = historical && Number.isFinite(model.freshness?.computed_at) && model.freshness.computed_at <= now ? model.freshness.computed_at : now
    // Producer-unknown/expired execution evidence (structured last_known from the reducer) is not a live run; client
    // feed-lag expiry alone (client_stale) keeps the running facts (t_ac5b75b41785415c).
    const runUnknown = b.kind === 'RUNNING' && !!b.last_known && !b.client_stale
    const deferred = !runUnknown && isDeferredWait(row, displayNow)
    const anom = rowAnomaly(row, 'waiting', displayNow, deferred, rowHealthFor(row))
    const compactNestedCard = isNestedChild && b.kind === 'CARD' && !historical && !deferred && anom.state === 'ok'
    const color = historical ? 'var(--muted-foreground)' : deferred ? SECTION_COLOR.waiting : b.kind === 'YOU' ? ALERT_TEXT : b.kind === 'DEPLOY' ? DEPLOY_COLOR
      : ['AGENT', 'RUNNING'].includes(b.kind) ? SECTION_COLOR.running : ['CI', 'PR', 'TIMER', 'CARD'].includes(b.kind) ? DELIVERY_COLOR : SECTION_COLOR.waiting
    const statusColor = historical ? color : ({failed: ALERT_TEXT, overdue: ALERT_TEXT, passed: SECTION_COLOR.ready, succeeded: SECTION_COLOR.ready, merged: SECTION_COLOR.ready, approved: SECTION_COLOR.ready}[b.status?.word] || color)
    const age = timestamp => Number.isFinite(timestamp) && timestamp > 0 && timestamp <= now
      ? formatClockText([{ timestamp, format: 'elapsed' }], displayNow) : '—'
    const ageColor = historical ? 'var(--muted-foreground)' : anom.severity === 'error' ? ALERT_TEXT : anom.severity === 'warning' ? SECTION_COLOR.waiting : 'var(--foreground)'
    const status = b.status || {}, statusText = status.clock_text?.text
      ? formatClockText(status.clock_text.text, displayNow) : status.text || null
    const hover = [title, row.detail, ...(row.details || [])].filter(Boolean).join('\n')
    const url = /^https?:\/\//.test(str(b.url)) ? b.url : null
    const action = url && ((row.actions || []).find(a => a.kind === 'open_url' && a.url === url) || {kind: 'open_url', url, label: 'Open blocker'})
    const token = { minWidth: 0, overflowWrap: 'anywhere' }
    const checks = b.checks
    const canUndefer = !runUnknown && isDirectlyDeferred(row, displayNow) && !!onAction && !!str(row?.id) && (row.source === 'card' || row.kind === 'card' || !!own)
    const diamond = resolveDiamondBtn(row, 'waiting', anom)
    const badges = healthBadges(row, anom)
    const accentBorder = !historical && anom.state !== 'ok' ? `2px solid ${anom.severity === 'error' ? ALERT_TEXT : SECTION_COLOR.waiting}` : undefined
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '', 'data-waiting-row': b.kind,
      'data-deferred': deferred ? '' : undefined,
      'data-last-known': historical ? '' : undefined, title: hover,
      onClick: onToggleExpand ? () => handleRowToggle(row.key) : undefined,
      style: { display: 'grid', gridTemplateColumns: diamond ? '12px minmax(0,1fr) 64px 22px' : '12px minmax(0,1fr) 64px', columnGap: 8, rowGap: 2, alignItems: 'start', padding: accentBorder ? '3px 4px 3px 6px' : '3px 4px', borderLeft: accentBorder, fontSize: 13, minWidth: 0, cursor: onToggleExpand ? 'pointer' : undefined }, children: [
      jsx('span', { 'aria-hidden': true, 'data-row-pip': 'waiting', 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': waitCategory(row) || undefined,
        ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {}),
        style: { ...box('waiting', row), ...(historical ? { border: `1.5px dashed ${waitColor(row)}` } : {}), justifySelf: 'center', marginTop: 5, ...(own && onAction ? {cursor: 'pointer'} : {}) } }),
      jsxs('div', { style: { minWidth: 0, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '2px 6px' }, children: [
        jsx('strong', { 'data-ask-title': '', title: hover, style: { minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '100%' }, children: title }),
        ...badges
      ] }),
      jsxs('span', { 'data-wait-age': '', style: { gridColumn: 3, gridRow: '1 / 3', textAlign: 'right', color: ageColor, fontWeight: anom.state !== 'ok' && !historical ? 600 : 400, fontVariantNumeric: 'tabular-nums', fontSize: 13, minWidth: 0 }, children: [
        jsx('span', { style: {display: 'block'}, children: age(b.kind === 'RUNNING' ? status.since : row.waiting_since) }),
        jsx('span', { style: {display: 'block', fontSize: 10.5, ...muted}, children: b.kind === 'RUNNING' ? (runUnknown ? 'last known' : 'running') : deferred ? 'deferred' : compactNestedCard ? 'queued' : 'waiting' })] }),
      diamond && jsx('span', { style: { gridColumn: 4, gridRow: '1 / 3', display: 'inline-flex', alignItems: 'flex-start', justifyContent: 'center', paddingTop: 1 }, children: diamond }),
      jsxs('div', { 'data-row-detail': '', 'data-blocker-line': '', style: { ...muted, gridColumn: 2, gridRow: 2, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '3px 7px', minWidth: 0, fontVariantNumeric: 'tabular-nums' }, children: [
        jsx('span', { 'data-blocker-kind': '', 'data-deferred-badge': deferred ? '' : undefined, style: {fontSize: 10, fontWeight: 600, color, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px', ...(deferred && !historical ? { background: 'color-mix(in srgb, #d29922 14%, transparent)' } : {})}, children: runUnknown ? 'UNKNOWN' : deferred ? 'DEFERRED' : b.kind }),
        ...(compactNestedCard ? [jsx('span', { 'data-blocker-target': '', style: token, children: 'queued behind parent' })] : [
        jsx('span', { 'data-blocker-target': '', style: token, children: b.target?.label }),
        jsxs('span', { 'data-blocker-status': '', style: {...token, display: 'inline-flex', alignItems: 'baseline', flexWrap: 'wrap', gap: 4}, children: [
          jsx('span', { 'data-blocker-dot': historical ? 'hollow' : 'solid', 'aria-hidden': true, style: {display: 'inline-block', width: 6, height: 6, borderRadius: '50%', border: `1px solid ${statusColor}`, background: historical ? 'transparent' : statusColor, flex: 'none'}, children: null }),
          jsx('span', { children: statusText || (runUnknown && status.word ? `status unknown · last known: ${status.word}` : status.word) || 'unknown' }),
          !statusText && Number.isFinite(status.since) && jsx('span', { 'data-blocker-age': '', style: {color}, children: age(status.since) })] }),
        checks && jsxs('span', { 'data-blocker-checks': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: 4}, children: [
          jsx('span', { 'data-check-meter': '', role: 'img', 'aria-label': `${checks.passed} passed, ${checks.failed} failed, ${checks.running} running of ${checks.total} checks`, style: {display: 'inline-flex', flexWrap: 'wrap', gap: 2, maxWidth: '100%'}, children: Array.from({length: Math.min(40, Math.max(0, checks.total))}, (_, i) => {
            const n = i * Math.max(1, checks.total) / Math.min(40, Math.max(1, checks.total))
            return jsx('span', { 'aria-hidden': true, style: {width: 5, height: 8, borderRadius: 1, background: n < checks.passed ? SECTION_COLOR.ready : n < checks.passed + checks.failed ? ALERT_TEXT : n < checks.passed + checks.failed + checks.running ? DELIVERY_COLOR : 'var(--border, #30363d)'} }, i)
          }) }),
          jsx('span', {children: `${checks.passed}/${checks.total}`}),
          checks.failed > 0 && jsx('span', {style: {color: ALERT_TEXT}, children: `· ${checks.failed} failed`})] }),
        b.then && jsxs('span', { 'data-blocker-then': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', gap: 5}, children: [
          jsx('span', {children: '→'}),
          jsx('span', {style: {fontSize: 10, fontWeight: 600, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px'}, children: b.then.kind}),
          jsx('span', {style: token, children: b.then.label}),
          b.then.status?.word && jsx('span', { 'data-blocker-leaf-status': '', children: b.then.status.clock_text?.text ? formatClockText(b.then.status.clock_text.text, displayNow) : b.then.status.word })] }),
        canUndefer && jsx('button', { type: 'button', 'data-operator-undefer': row.id, title: 'Undefer and release card to ready',
          style: { ...ghostBtn, minHeight: 20, fontSize: 11, padding: '0 7px', cursor: 'pointer', borderColor: SECTION_COLOR.waiting, color: SECTION_COLOR.waiting },
          onClick: e => { e.stopPropagation(); onAction(row, { kind: 'operator_undefer', target: cardTarget(row) }) }, children: 'Undefer' }),
        action && jsx('button', { type: 'button', 'data-open-url': '', 'data-blocker-link': '', title: url, 'aria-label': 'Open blocker', disabled: !onAction,
          style: {...askLinkBtn, fontSize: 12}, onClick: e => { e.stopPropagation(); onAction?.(row, action) }, children: '↗' })])] }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, gridColumn: '2 / 4', overflowWrap: 'anywhere' }, children: row.decision.text })
    ] }, row.key))
  }
  // Every other section: one compact line per row — state box, title, short detail; details/open on the right.
  // In progress keeps the old one-line shape: title, then where · model · how long right-aligned beside it.
  const lineRow = (row, section, isNestedChild = false) => {
    if (section === 'waiting' && row.blocker) return waitingRow(row, isNestedChild)
    // A finished row is already under "Done": its own `done`/`archived` label says nothing.
    const detail = section === 'done' && /^(done|archived)$/i.test(str(row.detail).trim()) ? '' : str(row.detail)
    // One line per row: title left, detail right. Only Stuck keeps its (orange) reason on a line of its own.
    const inline = (section !== 'stuck' || row.attention === 'triage_overdue') && !!detail
    const compact = section === 'waiting' || section === 'ready'
    const title = plain(row.title) || row.id
    const own = ownCard(row)
    const anom = rowAnomaly(row, section, now, false, rowHealthFor(row))
    const diamond = resolveDiamondBtn(row, section, anom)
    const badges = section === 'done' ? [] : healthBadges(row, anom)
    const eta = section === 'waiting' && deliveryWait(row) && renderWaitEta({ ...row.wait_eta, wait_kind: row.wait_kind }, now,
      own ? { 'data-open-own-card': '', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {})
    // The backend names the word of the detail that opens a link (`inline: "CI"`): that word is the link, no button.
    const word = action => {
      const w = str(action.inline).replace(/[^A-Za-z0-9 ]/g, '')
      const m = w && new RegExp(`(^|[^A-Za-z0-9_])(${w})(?![A-Za-z0-9_])`).exec(detail)
      return m ? { index: m.index + m[1].length, text: m[2] } : null
    }
    const linked = row.actions.find(action => action.kind === 'open_url' && /^https?:\/\//.test(str(action.url)) && word(action))
    const hit = linked && word(linked)
    const detailText = hit ? [detail.slice(0, hit.index),
      jsx('button', { type: 'button', 'data-open-url': '', 'data-inline-link': '', title: linked.label, disabled: !onAction, onClick: e => { e.stopPropagation(); onAction?.(row, linked) },
        style: { ...askLinkBtn, fontSize: 'inherit', padding: 0, cursor: onAction ? 'pointer' : 'default' }, children: hit.text }, 'inline'),
      detail.slice(hit.index + hit.text.length)] : detail
    const hover = [title, ...(row.details || [])].join('\n')
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '',
      onClick: onToggleExpand && section !== 'done' ? () => handleRowToggle(row.key) : undefined,
      style: { display: 'grid', gridTemplateColumns: '12px minmax(0,1fr) auto', columnGap: 8, alignItems: 'start', padding: '3px 4px', fontSize: 13, minWidth: 0, cursor: onToggleExpand && section !== 'done' ? 'pointer' : undefined }, children: [
      // The state box always draws (light blue for CI/clock, purple for deploy): the ETA readout sits at the far
      // right of a wide panel, so dropping the box left a delivery wait with no colour at all.
      jsx('span', { 'aria-hidden': true, 'data-row-pip': section, 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': (section === 'waiting' && waitCategory(row)) || undefined, ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {}),
        style: { ...box(section, row), justifySelf: 'center', marginTop: 5, ...(own && onAction ? { cursor: 'pointer' } : {}) } }),
      jsxs('div', { style: { minWidth: 0 }, children: [
        jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 10, minWidth: 0, flexWrap: 'wrap', rowGap: 1 }, children: [
          jsx('strong', { 'data-ask-title': '', title: hover, style: { flex: 1, minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title }),
          ...badges,
          section === 'running' && Number.isSafeInteger(row.unacked_directive_count) && row.unacked_directive_count > 0 && jsx('span', {
            'data-unacked-directives': row.unacked_directive_count, style: pill(SECTION_COLOR.waiting),
            title: 'Directives awaiting worker acknowledgement', children: `${row.unacked_directive_count} unacked directive${row.unacked_directive_count === 1 ? '' : 's'}` }),
          inline && jsx('span', { 'data-row-detail': '', 'data-run-meta': '', title: row.details?.join('\n') || detail,
            // Runtime ends in an elapsed clock. An unshrinkable metadata line
            // can extend past the clipped panel even though its DOM text exists.
            // Wrap the entire detail when necessary; never ellipsize its clock.
            style: { ...muted, flex: '0 1 auto', ...(compact ? { maxWidth: '60%', overflow: 'hidden', textOverflow: 'ellipsis' } : { maxWidth: '100%', overflowWrap: 'anywhere' }), whiteSpace: compact ? 'nowrap' : 'normal', ...(section === 'waiting' || row.attention === 'triage_overdue' ? { flex: '0 0 100%', maxWidth: '100%', overflow: 'visible', whiteSpace: 'normal', overflowWrap: 'anywhere' } : {}), fontVariantNumeric: 'tabular-nums', ...(row.quiet ? { color: SECTION_COLOR.stuck } : {}) }, children: detailText })
        ] }),
        !inline && detail && jsx('div', { 'data-row-detail': '', style: { ...muted, overflowWrap: 'anywhere', ...(section === 'stuck' ? { color: SECTION_COLOR.stuck } : {}) }, children: detail }),
        // An answered ask: one status line on its own card ("Done · delivers when this turn ends"); gone once delivered.
        row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text }),
        section === 'running' && operatorRoute && (row.source === 'card' || row.kind === 'card') && jsx(DirectiveComposer, { row, panel: operatorRoute }, `${routeKey(operatorRoute)}:${row.id}`)
      ] }),
      jsxs('span', { onClick: e => e.stopPropagation(), style: { display: 'flex', gap: 6, paddingTop: 1, alignItems: 'center' }, children: [eta, ...operatorButtons(row, section), ...openLinks(row, own, hit ? linked : null), diamond] })
    ] }, row.key))
  }
  // The backend owns parent/depth. Keep classification/counts on the original
  // section while drawing each row only once, beneath its published parent.
  const entries = MODEL_SECTIONS.flatMap(([section]) => model.sections[section].map(row => ({ row, section })))
  const nodes = new Map(entries.map(entry => [entry.row.key, entry]))
  for (const row of model.groups || []) nodes.set(row.key, { row, section: row.section || 'waiting' })
  const children = new Map()
  for (const entry of entries) {
    const parent = entry.row.parent
    if (parent && nodes.has(parent)) children.set(parent, [...(children.get(parent) || []), entry])
  }
  // Rows under the closed "done" disclosure are not visibly drawn: they never count as presented asks.
  const drawTree = ({ row: raw, section }, visited = new Set(), hidden = section === 'done') => {
    if (visited.has(raw.key)) return null
    const row = clockRow(raw, now)
    const isNestedChild = !!(raw.parent && nodes.has(raw.parent))
    if (isNestedChild && typeof row.nested_detail === 'string') row.detail = row.nested_detail
    const next = new Set([...visited, raw.key])
    const deferred = section === 'waiting' && isDeferredWait(row, now)
    const anom = rowAnomaly(row, section, now, deferred, rowHealthFor(row))
    const isAsk = (section === 'needs_you' && row.kind !== 'blocker') || row.kind === 'overdue'
    return jsxs('div', { 'data-tree-node': row.key, 'data-tree-depth': row.depth || 0,
      'data-tree-parent': row.parent || undefined, children: [
      isAsk ? askRow(row, hidden) : lineRow(row, section, isNestedChild),
      !isAsk && !hidden && rowDrawer(row, section, anom),
      children.has(row.key) && jsx('div', { 'data-tree-guide': '', style: {
        // Desktop publishes --dt-border, not the legacy --border alias. Keep
        // geometry independent of color resolution so missing tokens cannot erase guides.
        marginLeft: 9, paddingLeft: 15, borderLeftWidth: 1, borderLeftStyle: 'solid',
        borderLeftColor: 'var(--dt-border, var(--border, #768390))', minWidth: 0
      }, children: children.get(row.key).map(child => drawTree(child, next, hidden)) })
    ] }, row.key)
  }
  const roots = new Map(MODEL_SECTIONS.map(([section]) => [section, []]))
  const placedGroups = new Set()
  for (const entry of entries) {
    if (!entry.row.parent || !nodes.has(entry.row.parent)) roots.get(entry.section).push(entry)
    else {
      const parent = nodes.get(entry.row.parent)
      if (parent.row.kind === 'blocker' && !placedGroups.has(parent.row.key)) {
        roots.get(entry.section).push(parent)
        placedGroups.add(parent.row.key)
      }
    }
  }
  // Live session momentum & anomaly rollup using mutually exclusive buckets so chip counts
  // and segmented progress bar widths never double-count or exceed 100%.
  const openEntries = entries.filter(e => e.section !== 'done')
  let needsYouCount = 0, liveLooping = 0, liveStalled = 0, healthyRunning = 0, healthyWaiting = 0
  for (const e of openEntries) {
    if (e.section === 'needs_you') { needsYouCount++; continue }
    const a = rowAnomaly(e.row, e.section, now, e.section === 'waiting' && isDeferredWait(e.row, now), rowHealthFor(e.row))
    if (a.state === 'looping') liveLooping++
    else if (a.state !== 'ok' || e.section === 'stuck') liveStalled++
    else if (e.section === 'running') healthyRunning++
    else healthyWaiting++
  }
  const mom = model.header.momentum || panelHealth?.momentum || {}
  const doneTotal = Number.isFinite(mom.done) ? mom.done : model.sections.done.length
  const openTotal = openEntries.length
  const allTotal = doneTotal + openTotal
  const lastProgressAt = Number.isFinite(mom.last_progress_at) && mom.last_progress_at > 0 && mom.last_progress_at <= now ? mom.last_progress_at : null
  const lastProgressText = lastProgressAt ? formatClockText([{ timestamp: lastProgressAt, format: 'ago' }], now) : null
  const attentionTotal = needsYouCount + liveLooping + liveStalled
  const healthyTotal = healthyRunning + healthyWaiting
  const activeFilter = openTotal >= 4 ? filterMode : 'all'
  const entryNeedsAttention = entry => {
    const a = rowAnomaly(entry.row, entry.section, now, entry.section === 'waiting' && isDeferredWait(entry.row, now), rowHealthFor(entry.row))
    return entry.section === 'needs_you' || entry.section === 'stuck' || a.state !== 'ok'
  }
  const subtreeNeedsAttention = (entry, visited = new Set()) => {
    if (visited.has(entry.row.key)) return false
    if (entryNeedsAttention(entry)) return true
    const next = new Set([...visited, entry.row.key])
    return (children.get(entry.row.key) || []).some(child => subtreeNeedsAttention(child, next))
  }
  const matchesFilter = entry => {
    if (activeFilter === 'all' || entry.section === 'done') return true
    const hasAttn = subtreeNeedsAttention(entry)
    return activeFilter === 'attention' ? hasAttn : !hasAttn
  }
  const headerDecisionPending = openTotal > 0 && !needsYouCount && !freshness.stale && str(model.header?.label) !== 'Decision recorded' && (state === 'decision' || state === 'needs-you')
  const momentumStrip = !collapsed && allTotal > 0 && (openTotal > 0 || state === 'done' || state === 'idle') && (() => {
    const pct = n => `${Math.max(0, Math.min(100, (n / allTotal) * 100)).toFixed(1)}%`
    const verdictParts = []
    if (needsYouCount) verdictParts.push(`${needsYouCount} needs you`)
    else if (headerDecisionPending) verdictParts.push('Decision pending')
    if (liveLooping) verdictParts.push(`↻ ${liveLooping} looping`)
    if (liveStalled) verdictParts.push(`⚠ ${liveStalled} stalled`)
    const verdictColor = (needsYouCount || headerDecisionPending || liveLooping) ? ALERT_TEXT
      : liveStalled ? SECTION_COLOR.waiting
      : healthyRunning ? SECTION_COLOR.ready
      : DELIVERY_COLOR
    const verdictText = verdictParts.length ? verdictParts.join(' · ')
      : healthyRunning ? `Making progress · ${healthyRunning} running`
      : openTotal ? 'Waiting cleanly' : 'All done'
    const filterChip = (id, text, count) => jsx('button', {
      type: 'button', 'data-filter-chip': id,
      onClick: () => onFilterChange(id),
      style: {
        border: 0, borderRadius: 4, padding: '1px 6px', fontSize: 10.5, font: 'inherit', cursor: 'pointer',
        background: activeFilter === id ? 'color-mix(in srgb, var(--foreground) 12%, transparent)' : 'transparent',
        color: activeFilter === id ? 'var(--foreground)' : 'var(--muted-foreground)', fontWeight: activeFilter === id ? 600 : 400
      },
      children: `${text} ${count}`
    }, id)
    return jsxs('div', { 'data-momentum-bar': '', style: { marginTop: 4, display: 'grid', gap: 4, flexShrink: 0 }, children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 11, fontVariantNumeric: 'tabular-nums' }, children: [
        jsx('span', { 'data-momentum-verdict': '', style: { color: verdictColor, fontWeight: 600 }, children: verdictText }),
        jsx('span', { style: { ...muted }, children: `${doneTotal}/${allTotal} done${lastProgressText ? ` · last progress ${lastProgressText}` : ''}` }),
        openTotal >= 4 && onFilterChange && jsxs('span', { style: { marginLeft: 'auto', display: 'inline-flex', gap: 2, border: '1px solid var(--border)', borderRadius: 5, padding: 1 }, children: [
          filterChip('all', 'All', openTotal),
          filterChip('attention', 'Attention', attentionTotal),
          filterChip('healthy', 'Healthy', healthyTotal)
        ] })
      ] }),
      jsxs('div', { 'aria-hidden': true, style: { height: 3, width: '100%', borderRadius: 99, overflow: 'hidden', display: 'flex', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' }, children: [
        doneTotal > 0 && jsx('span', { style: { width: pct(doneTotal), background: SECTION_COLOR.ready } }),
        healthyRunning > 0 && jsx('span', { style: { width: pct(healthyRunning), background: `color-mix(in srgb, ${SECTION_COLOR.ready} 55%, transparent)` } }),
        healthyWaiting > 0 && jsx('span', { style: { width: pct(healthyWaiting), background: DELIVERY_COLOR } }),
        liveStalled > 0 && jsx('span', { style: { width: pct(liveStalled), background: SECTION_COLOR.waiting } }),
        (liveLooping + needsYouCount) > 0 && jsx('span', { style: { width: pct(liveLooping + needsYouCount), background: ALERT_TEXT } })
      ] })
    ] })
  })()
  return jsxs('section', { 'data-session-panel': '', 'data-hub-model': model.revision, 'data-selectable-text': 'true', 'aria-label': 'Session status', onMouseDown: keepTextSelectable,
    'data-collapsed': collapsed ? '' : undefined,
    // The frame never scrolls; only its body does, so the header (and its collapse control) stays reachable however
    // many rows and companion decisions the body holds.
    style: { ...frameStyle, padding: collapsed ? '6px 12px 4px' : '6px 12px 8px' }, children: [
    jsx('style', { 'data-panel-css': '', children: PANEL_CSS }),
    jsxs('header', { 'data-panel-header': '', style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12, lineHeight: '18px', minWidth: 0, flexShrink: 0 }, children: [
      // The caret minimizes the panel to this header line; a new ask or stuck item reopens it.
      jsxs(onToggle ? 'button' : 'span', { ...(onToggle ? { type: 'button', 'data-panel-toggle': '', 'aria-expanded': !collapsed,
          'aria-label': collapsed ? 'Expand session status' : 'Collapse session status',
          title: collapsed ? 'Expand' : 'Collapse (reopens when something new needs you or gets stuck)', onClick: onToggle } : {}),
        style: { display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--muted-foreground)', background: 'transparent', border: 0, padding: 0, font: 'inherit', cursor: onToggle ? 'pointer' : 'default' }, children: [
        onToggle && jsx('span', { 'aria-hidden': true, 'data-panel-caret': '', style: { display: 'inline-block', width: 10, fontSize: 10, transform: collapsed ? 'rotate(-90deg)' : 'none', transition: 'transform 120ms' }, children: '\u25be' }),
        jsx('span', { 'aria-hidden': true, 'data-panel-status-stripe': stripe, 'data-panel-status-revision': status?.revision,
          style: { width: 7, height: 7, borderRadius: '50%', background: statusColor } }),
        jsx('span', { children: 'This session' })
      ] }),
      jsx('span', { 'data-session-status': '', title: STATE_LABEL[state] || state, style: { color: statusColor }, children: label }),
      operatorRoute && detectSessionLane(model, currentSession) && jsx(LaneControl, {
        lane: detectSessionLane(model, currentSession), panel: operatorRoute
      }, `${routeKey(operatorRoute)}:${detectSessionLane(model, currentSession)}`),
      (() => {
        const ws = !freshness.stale && !headerDecisionPending && (state === 'waiting' || (model.sections.needs_you.length === 0 && model.sections.running.length === 0 && (model.sections.waiting.length > 0 || model.sections.ready.length > 0)))
          ? formatWaitSummary(panelHealth?.wait_summary, now)
          : null
        if (!ws) return null
        const timeColor = ws.overdue ? ALERT_TEXT : ws.slow ? SECTION_COLOR.waiting : ws.kind === 'DEPLOY' ? DEPLOY_COLOR : DELIVERY_COLOR
        const targetEl = ws.url && onAction
          ? jsx('button', {
              type: 'button', 'data-wait-summary-link': '', title: ws.url,
              onClick: e => { e.stopPropagation(); onAction({ key: 'wait-summary', actions: [] }, { kind: 'open_url', url: ws.url, label: ws.target }) },
              style: { ...askLinkBtn, fontSize: 12, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 260 },
              children: ws.target
            })
          : jsx('span', { 'data-wait-summary-target': '', style: { color: 'var(--foreground)', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 260 }, children: ws.target })
        return jsxs('span', { 'data-wait-summary': ws.kind, style: { display: 'inline-flex', alignItems: 'center', gap: 5, minWidth: 0, maxWidth: '100%', fontVariantNumeric: 'tabular-nums' }, children: [
          jsx('span', { style: { ...muted }, children: `· ${ws.prefix}` }),
          targetEl,
          ws.timeText && jsx('span', { 'data-wait-summary-time': '', style: { color: timeColor, fontWeight: ws.overdue || ws.slow ? 600 : 500, whiteSpace: 'nowrap' }, children: `· ${ws.timeText}` }),
          ws.moreCount > 0 && jsx('span', { 'data-wait-summary-more': '', title: ws.moreTitle, style: { ...muted, fontSize: 10.5, border: '1px solid var(--border)', borderRadius: 4, padding: '0 4px', whiteSpace: 'nowrap' }, children: `+${ws.moreCount} more` })
        ] })
      })(),
      (() => {
        const lane = detectSessionLane(model, currentSession)
        if (!lane && !onAddIdea) return null
        return jsxs('span', {
          'data-session-loop-controls': '',
          style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
          children: [
            lane && onOpenLoop
              ? jsx('button', {
                  type: 'button',
                  'data-action': 'open-loop-from-panel',
                  'data-lane': lane,
                  title: `Inspect ${lane} Repo Loop`,
                  onClick: e => { e.stopPropagation(); onOpenLoop(lane) },
                  style: { ...ghostBtn, fontSize: 11, padding: '1px 6px', height: 18, borderRadius: 999, cursor: 'pointer', color: ACCENT_TEXT },
                  children: `↻ ${lane}`
                })
              : null,
            onAddIdea
              ? jsx('button', {
                  type: 'button',
                  'data-action': 'add-loop-idea',
                  title: lane ? `Add idea to ${lane} loop` : 'Add idea to repo loop',
                  onClick: e => { e.stopPropagation(); onAddIdea(lane) },
                  style: { ...ghostBtn, fontSize: 11, padding: '1px 6px', height: 18, borderRadius: 999, cursor: 'pointer' },
                  children: '+ Idea'
                })
              : null
          ]
        })
      })(),
      jsx('span', { 'data-panel-freshness': '', title: dated ? `Source snapshot ${ageText} old` : 'Source snapshot age unavailable', style: { ...muted, marginLeft: 'auto', fontSize: 11, opacity: dated && freshness.age < 60 && !freshness.stale ? 0.45 : 1, color: freshness.stale ? SECTION_COLOR.waiting : muted.color }, children: dated ? `data ${Math.floor(freshness.age / 60)}m old` : 'data age unknown' }),
      // Header counts are numbered card squares (the Desktop's shared look); the section words are the tooltip.
      ...model.header.pips.map((pip, i) => jsx('span', { 'data-model-pip': pip.section, 'data-pip-category': pipCategory(pip), title: `${pip.count} ${pip.label}`, 'aria-label': `${pip.count} ${pip.label}`,
        style: { display: 'inline-flex' }, children: jsx(CountSquare, { category: pipCategory(pip), count: pip.count }) }, i)),
      // Counts are the hub's values, not row lengths, even if a test deliberately makes them disagree.
      ...MODEL_SECTIONS.map(([section]) => jsx('span', { 'data-model-count': section, hidden: true, children: model.header.counts[section] }, section))
    ] }),
    momentumStrip,
    // Collapsing removes the rows and every ask the header still counts. The body itself stays visible: what the
    // header does not count (delivery Check status / Retry, an ask the model omits, a queue error) is drawn by the
    // companion and must not disappear behind a quiet header.
    jsxs('div', { 'data-panel-body': '', 'data-body-collapsed': collapsed ? '' : undefined, style: bodyStyle, children: [
    ...MODEL_SECTIONS.map(([section, label]) => {
      const visibleRoots = roots.get(section).filter(matchesFilter)
      if (collapsed || !visibleRoots.length) return false
      const tally = new Map()
      if (section === 'waiting') for (const row of model.sections.waiting) if (row.blocker?.kind) {
        const displayNow = row.blocker.last_known && Number.isFinite(model.freshness?.computed_at) && model.freshness.computed_at <= now ? model.freshness.computed_at : now
        const kind = isDeferredWait(row, displayNow) ? 'DEFERRED' : row.blocker.kind
        tally.set(kind, (tally.get(kind) || 0) + 1)
      }
      const tallyText = [...tally].map(([kind, count]) => `${count} ${{CARD: 'card', AGENT: 'agent decision', RUNNING: 'running', DEFERRED: 'deferred'}[kind] || kind}`).join(' · ')
      const heading = jsx('h3', { 'data-section': section.replaceAll('_', '-'), style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: section === 'needs_you' ? ALERT_TEXT : section === 'stuck' ? SECTION_COLOR.stuck : 'var(--muted-foreground)' }, children: `${label} · ${model.header.counts[section]}${tallyText ? ` · ${tallyText}` : ''}` })
      if (section === 'stuck') {
        const activeStuckRoots = visibleRoots.filter(e => !isFinishedOutcomeCard(e.row))
        const finishedOutcomeRoots = visibleRoots.filter(e => isFinishedOutcomeCard(e.row))
        const blocks = []
        if (activeStuckRoots.length) {
          const activeHeading = jsx('h3', { 'data-section': 'stuck', style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: SECTION_COLOR.stuck }, children: `${label} · ${activeStuckRoots.length}` })
          const stalledActive = activeStuckRoots.filter(e => !isResolving(e.row.key))
          const activeBatchBtn = onResolveBatch && stalledActive.length > 1 && jsxs('button', {
            type: 'button', 'data-resolve-all-stalled': 'stuck',
            title: `Ask this session to inspect all ${stalledActive.length} stalled/looping cards and resolve them`,
            onClick: () => onResolveBatch(stalledActive),
            style: {
              marginLeft: 'auto', border: 0, background: 'transparent', color: ACCENT_TEXT,
              display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
              padding: '1px 6px', borderRadius: 4, cursor: 'pointer', font: 'inherit'
            },
            children: [aiDiamondSvg(), jsx('span', { children: `Resolve all (${stalledActive.length})` })]
          })
          blocks.push(jsxs('div', { 'data-model-section': 'stuck', children: [
            jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [activeHeading, activeBatchBtn] }),
            ...activeStuckRoots.map(entry => drawTree(entry))
          ] }, 'stuck'))
        }
        if (finishedOutcomeRoots.length) {
          const outHeading = jsx('h3', { 'data-section': 'failed-outcomes', style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: ALERT_TEXT }, children: `Failed outcomes · ${finishedOutcomeRoots.length}` })
          blocks.push(jsxs('div', { 'data-model-section': 'failed_outcomes', children: [
            jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [outHeading] }),
            ...finishedOutcomeRoots.map(entry => drawTree(entry))
          ] }, 'failed_outcomes'))
        }
        return blocks
      }
      const stalledInSection = (section === 'waiting')
        ? visibleRoots.filter(e => !isResolving(e.row.key) && rowAnomaly(e.row, section, now, isDeferredWait(e.row, now), rowHealthFor(e.row)).state !== 'ok')
        : []
      const batchBtn = onResolveBatch && stalledInSection.length > 1 && jsxs('button', {
        type: 'button', 'data-resolve-all-stalled': section,
        title: `Ask this session to inspect all ${stalledInSection.length} stalled/looping cards and resolve them`,
        onClick: () => onResolveBatch(stalledInSection),
        style: {
          marginLeft: 'auto', border: 0, background: 'transparent', color: ACCENT_TEXT,
          display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
          padding: '1px 6px', borderRadius: 4, cursor: 'pointer', font: 'inherit'
        },
        children: [aiDiamondSvg(), jsx('span', { children: `Resolve all (${stalledInSection.length})` })]
      })
      const rows = visibleRoots.map(entry => drawTree(entry))
      // Finished history stays one click away (closed by default), as before the cutover.
      if (section === 'done') return jsxs('details', { 'data-model-section': section, style: { marginTop: 12 }, children: [
        jsx('summary', { style: { margin: '0 0 6px', listStylePosition: 'inside', color: 'var(--muted-foreground)' }, children: heading }), ...rows
      ] }, section)
      return jsxs('div', { 'data-model-section': section, children: [jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [heading, batchBtn] }), ...rows] }, section)
    }),
    // Evaluated after the sections above (array order), so `drawn` holds exactly the asks this render drew.
    companion?.({ state: 'presented', collapsed: !!collapsed, drawn: collapsed ? {} : { ...drawn }, counted: modelAsks(model) }) || null
    ] })
  ] })
}

const MODEL_INTENT_PREFIX = 'hermes.sessionPanel.decision.v1:'
const modelDecisions = new Map()
// Presentation-only receipt overlay. Never mutate the canonical cached model or
// infer executor state from a recorded choice. Exact source/owner/revision fences
// keep an unrelated ask (including another gateway's identical id) untouched.
const provisionalDecisions = new Map()
export function decisionPresentation(model, route) {
  if (!model) return model
  const moving = askRows(model).filter(row => [...provisionalDecisions.values()].some(p =>
    routeKey(p.sourceRoute) === routeKey(route) && p.key === modelDecisionKey(row)))
  if (!moving.length) return model
  const fromStuck = moving.filter(row => row.kind === 'overdue').length
  const sections = { ...model.sections,
    needs_you: model.sections.needs_you.filter(row => !moving.includes(row)),
    stuck: model.sections.stuck.filter(row => !moving.includes(row)),
    waiting: [...model.sections.waiting, ...moving.map(row => ({ ...row, detail: '', options: [],
      ...(row.kind === 'overdue' ? { kind: 'card', attention: undefined } : {}),
      actions: row.actions.filter(a => a.kind !== 'decide'),
      decision: { request_id: row.request_id, text: modelDecisionStatus(row)?.text || 'Decision recorded; updating status…' } }))] }
  const counts = { ...model.header.counts, needs_you: model.header.counts.needs_you - (moving.length - fromStuck),
    stuck: model.header.counts.stuck - fromStuck,
    waiting: model.header.counts.waiting + moving.length }
  const pips = sectionsPips(sections, counts, model.header.pips)
  return { ...model, sections, header: { ...model.header, counts, pips,
    ...(counts.needs_you === 0 ? { label: 'Decision recorded' } : {}) } }
}
const isAuroraAction = a => !!a && a.kind === 'decide' && (a.target === 'aurora' || !!(a.ask_id || a.card_id || a.request_id))
const modelDecisionKey = row => {
  const a = (row.actions || []).find(x => x.kind === 'decide')
  return JSON.stringify([
    'aurora',
    a?.session_id || a?.owner?.storedSessionId || row.session_id || '',
    a?.ask_id || row.ask_id || (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : '') || '',
    a?.card_id || row.card_id || (row.source === 'card' ? row.id : '') || '',
    row.request_revision ?? a?.revision ?? 1,
  ])
}
export function modelDecisionStatus(row) {
  const key = modelDecisionKey(row)
  if (modelDecisions.has(key)) return modelDecisions.get(key)
  try {
    const intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
    if (intent?.notStarted) return { locked: true, retry: true, text: 'Decision was not started. Retry the same decision.' }
    if (intent) return { locked: true, auroraRetry: intent.target === 'aurora', text: 'Decision outcome unknown — check status before choosing again.' }
  } catch {}
  return null
}
const modelApi = (path, opts) => window.hermesDesktop.api({ path, timeoutMs: 10_000, ...opts })
async function chooseAuroraOption(row, option, action, sourceRoute, { call, clicked }) {
  const rawAskId = action.ask_id ?? row.ask_id ?? (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : null)
  const cardId = action.card_id ?? row.card_id ?? (row.source === 'card' ? row.id : null)
  const session = action.session_id || row.session_id || action.owner?.storedSessionId || sourceRoute?.session
  if ((!rawAskId && !cardId) || !session || !option?.choice_id) throw Error('No canonical decision binding')
  if ((action.request_id && row.request_id && action.request_id !== row.request_id) ||
      (Number.isSafeInteger(action.revision) && Number.isSafeInteger(row.request_revision) && action.revision !== row.request_revision)) {
    throw Error('No canonical decision binding')
  }
  const key = modelDecisionKey(row)
  if (modelDecisionStatus(row)?.locked) return
  if (action.admission !== undefined) {
    try {
      const a = action.admission
      if (!a || !Array.isArray(a.choices) || typeof a.scope_complete !== 'boolean' || typeof a.resolved !== 'boolean') throw Error('Invalid decision binding. Refresh the panel before choosing.')
      const choice = a.choices.find(c => c.id === option.choice_id)
      if (a.state !== 'open' || a.resolved || !choice || !['approve', 'answer', 'revise', 'decline'].includes(choice.effect)) throw Error('Request changed. Refresh the panel before choosing.')
      if (['approve', 'answer'].includes(choice.effect) && !a.scope_complete) throw Error('The complete scope is not available. No decision posted.')
    } catch (e) {
      decisionFailed(key, e, true)
      return
    }
  }
  const choices = Array.isArray(action.choices) ? action.choices : (Array.isArray(action.admission?.choices) ? action.admission.choices : [])
  const choiceMeta = choices.find(c => c?.id === option.choice_id)
  const choiceAction = option.choice_action || option.action || choiceMeta?.choice_action || choiceMeta?.action || undefined
  const answerText = option.answer_text ?? choiceMeta?.label ?? option.name ?? option.label ?? undefined
  const idempotencyKey = globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `aurora-${Date.now()}-${Math.random().toString(36).slice(2)}`
  const route = {
    connectionId: sourceRoute?.connectionId,
    profile: action.owner?.profile || sourceRoute?.profile || 'default',
    session,
  }
  const body = {
    session,
    ...(rawAskId ? { askId: rawAskId } : {}),
    ...(cardId ? { cardId } : {}),
    choiceId: option.choice_id,
    ...(choiceAction ? { choiceAction, choice_action: choiceAction } : {}),
    ...(answerText != null ? { answerText: String(answerText) } : {}),
    idempotencyKey,
  }
  const intent = { target: 'aurora', key, route, sourceRoute: sourceRoute || route, session, askId: rawAskId || null, cardId: cardId || null, body, decision: body }
  try {
    // Retain BEFORE POST. A timeout or reload must not permit a second choice or new key.
    window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
    modelDecisions.set(key, { locked: true, text: 'Submitting decision…' }); modelChanged()
    const posted = performance.now()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body })
    feedLog(`aurora decision response state=${data?.state || 'unknown'} post_ms=${(performance.now() - posted).toFixed(1)} elapsed_ms=${(performance.now() - clicked).toFixed(1)}`)
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
    const operationId = data.idempotency_key || idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
    provisionalDecisions.set(operationId, { ...intent, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  }
}
const auroraRetriesInFlight = new Set()
export async function replyToAuroraAsk(row, text, sourceRoute, { call = modelApi } = {}) {
  const trimmed = str(text).trim()
  if (!trimmed) return
  const action = (row.actions || []).find(isAuroraAction)
  if (!action) return
  const rawAskId = action.ask_id ?? row.ask_id ?? (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : null)
  const cardId = action.card_id ?? row.card_id ?? (row.source === 'card' ? row.id : null)
  const session = action.session_id || row.session_id || action.owner?.storedSessionId || sourceRoute?.session
  const key = modelDecisionKey(row)
  if ((!rawAskId && !cardId) || !session) {
    modelDecisions.set(key, { locked: false, text: 'Reply unavailable: missing decision binding.' }); modelChanged()
    return
  }
  if (modelDecisionStatus(row)?.locked) return
  const idempotencyKey = globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `aurora-reply-${Date.now()}-${Math.random().toString(36).slice(2)}`
  const route = {
    connectionId: sourceRoute?.connectionId,
    profile: action.owner?.profile || sourceRoute?.profile || 'default',
    session,
  }
  const body = {
    session,
    ...(rawAskId ? { askId: rawAskId } : {}),
    ...(cardId ? { cardId } : {}),
    choiceAction: 'release',
    answerText: trimmed,
    idempotencyKey,
  }
  const intent = { target: 'aurora', key, route, sourceRoute: sourceRoute || route, session, askId: rawAskId || null, cardId: cardId || null, body, decision: body }
  try {
    window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
    modelDecisions.set(key, { locked: true, text: 'Sending reply…' }); modelChanged()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body })
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Reply delivery failed')
    const operationId = data.idempotency_key || idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Reply delivered.' })
    provisionalDecisions.set(operationId, { ...intent, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  }
}
export async function retryAuroraDecision(row, { call = modelApi } = {}) {
  const key = modelDecisionKey(row)
  if (auroraRetriesInFlight.has(key)) return
  let intent = null
  try { intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null') } catch { return }
  if (!intent || intent.target !== 'aurora' || !intent.body) return
  const route = intent.route || intent.sourceRoute
  auroraRetriesInFlight.add(key)
  try {
    modelDecisions.set(key, { locked: true, text: 'Retrying decision…' }); modelChanged()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body: intent.body })
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
    const operationId = data.idempotency_key || intent.body?.idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
    provisionalDecisions.set(operationId, { ...intent, key, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  } finally {
    auroraRetriesInFlight.delete(key)
  }
}
export async function chooseModelOption(row, option, sourceRoute, { call = modelApi } = {}) {
  const clicked = performance.now()
  const action = (row.actions || []).find(isAuroraAction)
  if (!action) throw Error('No canonical decision binding')
  return await chooseAuroraOption(row, option, action, sourceRoute, { call, clicked })
}
function decisionFailed(key, e, admission = false, operationId = null) {
  for (const [id, p] of provisionalDecisions) if (p.key === key && (operationId == null || id === operationId)) provisionalDecisions.delete(id)
  const retained = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
  const message = String(e?.message || e).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
  // Aurora CP executes POST /v1/state/actions inside a single transaction, so a
  // definitive 400/403/422 admission rejection rolls back without committing.
  // Unlock the buttons instead of stranding the user in "Outcome unknown".
  const definitiveReject = admission && retained?.target === 'aurora' && /^(?:400|403|422)\b/.test(message)
  if (definitiveReject) {
    window.localStorage.removeItem(MODEL_INTENT_PREFIX + key)
    modelDecisions.set(key, { locked: false, retry: false, text: `Decision rejected: ${message}` })
    modelChanged()
    return
  }
  // This exact server refusal occurs BEFORE the work is admitted. Generic 503,
  // transport failures and timeouts remain uncertain and can never repost.
  const notStarted = admission && !!retained && /^503\b[^\n]*Decision not started: capacity busy/.test(message)
  // Aurora /v1/state/actions is idempotent on idempotencyKey, so retained Aurora
  // intents always keep a safe same-key retry button alongside Check status.
  const auroraRetry = retained?.target === 'aurora' && !notStarted
  if (retained && notStarted) window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify({ ...retained, notStarted: true }))
  modelDecisions.set(key, {
    locked: !!retained,
    retry: notStarted,
    auroraRetry,
    text: notStarted ? 'Decision was not started. Retry the same decision.' : retained ? `Outcome unknown: ${e.message}. Check status; do not choose again.` : e.message,
  })
  modelChanged()
}
const isAsksUnavailableDiagnostic = diagnostics =>
  Array.isArray(diagnostics) && diagnostics.includes('aurora asks unavailable')
async function refreshDecisionPanel(intent, call, timing = null) {
  const route = intent.sourceRoute || intent.route
  const started = performance.now()
  // A background response belongs to one frozen intent, not every same-ID ask
  // in this panel. Another owner/revision may have been answered in the meantime.
  const ownReceipt = (id, p) => id === timing?.operationId &&
    routeKey(p.sourceRoute) === routeKey(route) &&
    p.key === intent.key
  try {
    const data = await call('/api/plugins/session-panel/decision-refresh', { ...route, method: 'POST', body: { session: route.session } })
    if (data?.bundle?.session !== route.session || !validModel(data.bundle.model) || typeof data.epoch !== 'string' || !Number.isSafeInteger(data.rev)) throw Error('Panel refresh unavailable')
    if (isAsksUnavailableDiagnostic(data.bundle.model.diagnostics)) throw Error('Canonical decision status unavailable')
    const cur = feeds.get(connKey(route.connectionId, route.profile))
    if (cur && (cur.feed !== data.feed || cur.epoch !== data.epoch)) throw Error('Panel feed changed; check status')
    // An unrelated chat may have advanced the connection cursor. The per-scope
    // version fence below, not that global cursor, owns this model's freshness.
    // Replace the temporary receipt presentation with canonical classification.
    for (const [id, p] of provisionalDecisions) if (ownReceipt(id, p)) provisionalDecisions.delete(id)
    ingestBundle(route.connectionId, route.profile, data.bundle, data)
    modelChanged()
    feedLog(`decision model-applied refresh_ms=${(performance.now()-started).toFixed(1)} rev=${data.rev}`)
  } catch (e) {
    log('decision recorded; panel refresh deferred', e?.message || e)
    for (const [id, p] of provisionalDecisions) if (ownReceipt(id, p)) decisionFailed(p.key, e, false, id)
  }
}
export async function checkModelDecision(row, { call = modelApi } = {}) {
  const key = modelDecisionKey(row)
  const intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
  if (!intent) return
  let retryPost = false
  try {
    if (intent.target !== 'aurora' || (!intent.askId && !intent.cardId && !intent.body)) {
      throw Error('No canonical decision binding')
    }
    const route = intent.route || intent.sourceRoute
    if (intent.notStarted) {
      delete intent.notStarted
      window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
      modelDecisions.set(key, { locked: true, text: 'Submitting decision…' }); modelChanged()
      retryPost = true
      const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body: intent.body })
      if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
      const operationId = data.idempotency_key || intent.body?.idempotencyKey
      modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
      provisionalDecisions.set(operationId, { ...intent, key, operationId })
      modelChanged()
      await refreshDecisionPanel(intent, call, { operationId })
      return
    }
    const session = intent.session || route?.session
    const statusData = await call(`/api/plugins/session-panel/asks?session=${encodeURIComponent(session)}`, route)
    if (!statusData?.ok || !Array.isArray(statusData.asks)) {
      throw Error(statusData?.detail || statusData?.error || 'Aurora asks status check failed')
    }
    const asks = statusData.asks
    const stillOpen = asks.some(a =>
      (intent.askId && (a.id === intent.askId || a.ask_id === intent.askId)) ||
      (intent.cardId && a.card_id === intent.cardId)
    )
    if (!stillOpen) {
      const operationId = intent.body?.idempotencyKey || key
      modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
      provisionalDecisions.set(operationId, { ...intent, key, operationId })
      modelChanged()
      await refreshDecisionPanel(intent, call, { operationId })
    } else {
      window.localStorage.removeItem(MODEL_INTENT_PREFIX + key)
      modelDecisions.set(key, { locked: false, text: 'Decision was not recorded yet; you can choose again.' })
      modelChanged()
    }
  } catch (e) { decisionFailed(key, e, retryPost) }
  modelChanged()
}
/** Open the chat that owns a card, on that card's gateway (a remote gateway gets an explicit owner route). */
export async function openSessionAction(action, panel = panelRoute()) {
  const t = action?.target
  if (!str(t?.session) || typeof host.openSession !== 'function') return false
  const profile = str(t.profile) || 'default'
  const connectionId = t.gateway ? connectionForHubGateway(t.gateway) : panel.connectionId
  if (!connectionId) { host.notify?.({ kind: 'error', message: 'The gateway that holds this session is not connected.' }); return false }
  let kind = null
  try { kind = (host.state?.gateways?.get?.() || []).find(g => g?.id === connectionId)?.kind || null } catch {}
  const route = { connectionId, mode: kind === 'local' ? 'local' : 'remote', profile, targetProfile: profile }
  try { await host.openSession(str(t.session), { route }); return true }
  catch (e) { host.notify?.({ kind: 'error', message: `Couldn’t open session: ${e?.message || e}` }); return false }
}
/** Unhide/materialize a card's working session on its gateway, then navigate Desktop directly into that session. */
export async function openWorkingSessionAction(action, panel = panelRoute()) {
  const t = action?.target
  const cardId = str(t?.id)
  if (!cardId) return false
  const profile = str(t?.profile || panel?.profile || 'default')
  const isAurora = str(t?.gateway).toLowerCase() === 'aurora'
  const connectionId = t?.gateway && !isAurora ? connectionForHubGateway(t.gateway) : panel?.connectionId
  if (!connectionId) { host.notify?.({ kind: 'error', message: 'The gateway that holds this working session is not connected.' }); return false }
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  let sessionId = str(t?.session) || `card_sess_${cardId}`
  if (typeof bridge === 'function') {
    try {
      const body = { cardId, session: str(panel?.session) || undefined }
      if (str(t?.wip_branch)) body.wipBranch = str(t.wip_branch)
      const res = await bridge({
        path: '/api/plugins/session-panel/open-working-session',
        connectionId,
        profile,
        method: 'POST',
        timeoutMs: 40_000,
        body,
      })
      if (str(res?.worker_session_id)) sessionId = str(res.worker_session_id)
      if (str(res?.takeover_error)) {
        host.notify?.({
          kind: 'warning',
          message: `Opened transcript only for ${sessionId}: local worktree was not bound (${str(res.takeover_error)}).`,
        })
      } else if (res?.cwd_bound === false || (res?.takeover_worktree_path && res?.cwd_bound !== true)) {
        const wtInfo = str(res?.takeover_worktree_path) ? ` (${str(res.takeover_worktree_path)})` : ''
        host.notify?.({
          kind: 'warning',
          message: `Opening working session ${sessionId}; server did not confirm takeover directory binding${wtInfo}.`,
        })
      }
    } catch (e) {
      host.notify?.({ kind: 'error', message: `Couldn’t materialize working session: ${e?.message || e}` })
      return false
    }
  }
  return openSessionAction(
    { kind: 'open_session', target: { session: sessionId, gateway: isAurora ? '' : str(t?.gateway), profile } },
    panel,
  )
}
/** Open an http(s) link from a row (CI run, PR) with the OS handler; never a navigation of the Desktop window. */
export async function openUrl(url) {
  if (!/^https?:\/\//.test(str(url))) return false
  try { if (await osApi?.openExternal?.(url)) return true } catch {}
  try { if (typeof window !== 'undefined' && window.open?.(url, '_blank', 'noopener')) return true } catch {}
  host.notify?.({ kind: 'error', message: `Couldn’t open ${url}` })
  return false
}
/** True while the focused chat's cached hub model carries the one status line for this answered request. */
export function showsDecision(requestId, route = panelRoute()) {
  if (unsupportedFeed(route)) return false
  const model = decisionPresentation(cachedModel(route), route)
  return !!requestId && !!model && MODEL_SECTIONS.some(([section]) => model.sections?.[section]?.some(row => row?.decision?.request_id === requestId))
}
export function PendingModel({ waiting, onRetry }) {
  return jsxs('div', { 'data-hub-model-pending': '', role: 'status', children: [
    waiting ? 'Loading session status…' : 'Session status is taking longer than usual. ',
    !waiting && jsx('button', { type: 'button', onClick: onRetry, children: 'Retry' })
  ] })
}
// Each mounted panel owns a short lease; sidebar registrations are not visibility.
// Scopes whose mounted Panel hosts the decision queue in its body.
const hostedScopes = new Map()
const hostingChanged = () => { try { window.dispatchEvent?.(new window.Event('hermes:session-panel-hosting')) } catch {} }
/** A mounted panel replaces legacy progress even while its model is loading or unavailable.
 * Never use this presentation predicate as decision or data authority. */
export function ownsProgress(route) {
  const own = panelRoute()
  return !!route?.connectionId && route.connectionId === own.connectionId && !!route.session && route.session === own.session &&
    (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** Whether a mounted Panel hosts the queue for the focused chat. The connection comes from this plugin's own
 * route (one source); the caller's session and profile must still be the focused ones. */
export function hostsQueue(route) {
  const own = panelRoute()
  return !!route?.session && route.session === own.session && (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** Decision companion retired; session-panel renders Aurora asks directly. */
export function companionFor() {
  return null
}
export function watchPanel(route) {
  const subscriber = `panel-${Math.random().toString(36).slice(2)}-${Date.now()}`
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!bridge || !route?.session || !route.connectionId) return () => {}
  const send = visible => {
    void Promise.resolve().then(() => bridge({ path: FEED_PATH, method: 'POST',
      connectionId: route.connectionId, profile: route.profile || 'default', timeoutMs: 5000,
      body: { sessions: [], subscriber, visible_session: visible ? route.session : null }
    })).catch(() => {})
  }
  const renew = () => send(typeof document === 'undefined' || !document.hidden)
  renew()
  const timer = setInterval(renew, 30000)
  if (typeof document !== 'undefined') document.addEventListener?.('visibilitychange', renew)
  return () => {
    clearInterval(timer)
    if (typeof document !== 'undefined') document.removeEventListener?.('visibilitychange', renew)
    send(false)
  }
}
export function Panel() {
  const [, tick] = useState(0)
  const [retry, setRetry] = useState(0)
  const [pending, setPending] = useState(null)
  const [process, setProcess] = useState(null)
  const [expandedKeys, setExpandedKeys] = useState(() => new Set())
  const [resolvingKeys, setResolvingKeys] = useState(() => new Set())
  const [filterMode, setFilterMode] = useState('all')
  const [ideaPrompt, setIdeaPrompt] = useState(null) // { lane, value, submitting } | null
  useValue(host.state.focusedStoredSessionId)
  useValue(host.state.focusedSessionOwner || host.state.connectionId)
  useValue(host.state.connectionId)
  useValue(host.state.profile || host.state.connectionId)
  const route = panelRoute(), scope = routeKey(route)
  useEffect(() => { setProcess(null); setExpandedKeys(new Set()); setResolvingKeys(new Set()); setFilterMode('all') }, [scope])
  useEffect(() => watchPanel(route), [scope])
  useEffect(() => {
    if (!route.session) return
    hostedScopes.set(scope, (hostedScopes.get(scope) || 0) + 1); hostingChanged()
    return () => { const n = (hostedScopes.get(scope) || 1) - 1; if (n > 0) hostedScopes.set(scope, n); else hostedScopes.delete(scope); hostingChanged() }
  }, [scope])
  useEffect(() => {
    const fn = () => tick(v => v + 1)
    modelSubs.add(fn)
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('hermes-lane-deck-change', fn)
    }
    return () => {
      modelSubs.delete(fn)
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('hermes-lane-deck-change', fn)
      }
    }
  }, [])
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) tick(v => v + 1) }, 1000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    let active = true
    noteRecent(route)
    setPending({ scope, waiting: true })
    void feedReconcile(route)
    const wait = ms => new Promise(r => setTimeout(r, ms))
    void (async () => {
      await feedFocus(route, { active: () => active, wait })
      if (!active) return
      setPending({ scope, waiting: false })
      for (let i = 0; active && !cachedModel(route); i++) {
        await wait(FEED_FOCUS.retryMs[Math.min(i, FEED_FOCUS.retryMs.length - 1)])
        if (!active || cachedModel(route)) break
        await feedFocus(route, { active: () => active, wait, delays: [0] })
      }
    })()
    return () => { active = false }
  }, [scope, retry])
  const model = decisionPresentation(cachedModel(route), route)
  if (!route.session) return null
  if (typeof window !== 'undefined' && typeof window.__hermesLaneDeckCoversSession === 'function' && window.__hermesLaneDeckCoversSession(route.session, route.connectionId)) {
    return null
  }
  if (unsupportedFeed(route)) return bodyFrame(jsx('div', { role: 'alert', 'data-session-panel-error': '',
    children: `Session panel isn't served for profile ${route.profile || 'default'} on ${route.connectionId}: ${feeds.get(connKey(route.connectionId, route.profile)).reason}. Retry when this gateway/profile serves the session panel.` }, 'error'))
  if (!model) return bodyFrame(jsx(PendingModel, { waiting: pending?.scope !== scope || pending.waiting, onRetry: () => setRetry(v => v + 1) }, 'pending'))
  const collapsed = isCollapsed(model, readCollapsed(scope))
  const markResolving = keys => {
    setResolvingKeys(prev => { const next = new Set(prev); for (const k of keys) next.add(k); return next })
    setTimeout(() => {
      setResolvingKeys(prev => {
        if (!keys.some(k => prev.has(k))) return prev
        const next = new Set(prev); for (const k of keys) next.delete(k); return next
      })
    }, 90_000)
  }
  const panelHealth = healthCache.get(scope) || null
  const panel = renderModel(model, {
    operatorRoute: route,
    companion: null,
    panelHealth,
    // Cold/legacy cache has no source clock: absence of a heartbeat is not a voucher.
    vouched: feedVouches(route),
    collapsed,
    currentSession: route.session,
    expandedKeys,
    resolvingKeys,
    filterMode,
    onFilterChange: setFilterMode,
    onToggleExpand: key => setExpandedKeys(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key); else next.add(key)
      return next
    }),
    onResolve: (row, { section = 'waiting', note = '' } = {}) => {
      const enriched = panelHealth?.rows?.[row.key] ? { ...row, health: row.health || panelHealth.rows[row.key] } : row
      const prompt = buildResolvePrompt(enriched, { note, section })
      void sendResolveToSession(route.session, prompt).then(outcome => {
        if (outcome === 'submitted') markResolving([row.key])
      })
    },
    onResolveBatch: entries => {
      if (!entries?.length) return
      const enriched = entries.map(e => ({ ...e, row: panelHealth?.rows?.[e.row.key] ? { ...e.row, health: e.row.health || panelHealth.rows[e.row.key] } : e.row }))
      const prompt = buildBatchResolvePrompt(enriched)
      void sendResolveToSession(route.session, prompt).then(outcome => {
        if (outcome === 'submitted') markResolving(entries.map(e => e.row.key))
      })
    },
    onOpenLoop: lane => {
      if (typeof window !== 'undefined' && window.__inbox?.store?.selectSidebarLane) {
        window.__inbox.store.selectSidebarLane(lane)
      } else if (typeof window !== 'undefined' && window.__inbox?.store?.openLoopDetail) {
        window.__inbox.store.openLoopDetail(lane, 'progress')
      } else {
        host.navigate?.('/loops')
      }
    },
    onAddIdea: lane => {
      setIdeaPrompt(prev => (prev ? null : { lane: str(lane), value: '', submitting: false }))
    },
    onToggle: () => { writeCollapsed(scope, collapsed ? null : attentionKeys(model)); tick(v => v + 1) },
    onChoose: (row, option) => void chooseModelOption(row, option, route),
    onReply: (row, text) => void replyToAuroraAsk(row, text, route),
    onRetry: row => void retryAuroraDecision(row),
    decisionStatus: modelDecisionStatus, onCheck: row => void checkModelDecision(row),
    onAction: (row, action) => {
      if (action.kind === 'open_url') { void openUrl(action.url); return }
      if (action.kind === 'open_session') { void openSessionAction(action, route); return }
      if (action.kind === 'open_working_session') { void openWorkingSessionAction(action, route); return }
      if (action.kind === 'open_process') {
        try {
          if (typeof host.requestProfile !== 'function' || !sdk.Dialog) throw Error('Opening processes requires a newer Desktop build.')
          const target = Object.freeze({...action.target, title: row.title, detail: row.detail})
          const ownerRoute = processRoute(target)
          setProcess({target, route: ownerRoute, scope})
        } catch (e) { host.notify?.({kind: 'error', message: String(e?.message || e)}) }
        return
      }
      const t = action.target
      if (!t?.id) return
      const isAuroraGateway = str(t.gateway).toLowerCase() === 'aurora'
      const connectionId = t.gateway && !isAuroraGateway
        ? (connectionForHubGateway(t.gateway) || null)
        : route.connectionId
      if (!connectionId) { host.notify?.({ kind: 'error', message: 'Card owner connection unavailable.' }); return }
      if (action.kind === 'operator_release' || action.kind === 'operator_archive' || action.kind === 'operator_undefer' || action.kind === 'operator_dismiss_outcome') {
        const profile = t.profile || route.profile || 'default'
        const isDismiss = action.kind === 'operator_dismiss_outcome'
        const isUndefer = action.kind === 'operator_undefer'
        const isRelease = action.kind === 'operator_release' || isUndefer
        const actionName = isDismiss ? 'dismiss_outcome' : (isUndefer ? 'undefer' : (isRelease ? 'release' : 'archive'))
        const stripRemotePrefix = e => String(e?.message || e).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
        // Unified Aurora /session-panel/card-action; undefer falls back to release on older hubs (400).
        const runAction = modelApi('/api/plugins/session-panel/card-action', {
          connectionId, profile,
          method: 'POST',
          body: { cardId: t.id, action: actionName, session: route.session }
        }).catch(e => {
          const msg = stripRemotePrefix(e)
          if (isUndefer && /^400\b/.test(msg)) {
            return modelApi('/api/plugins/session-panel/card-action', {
              connectionId, profile,
              method: 'POST',
              body: { cardId: t.id, action: 'release', session: route.session }
            })
          }
          throw e
        })
        const verb = isDismiss ? 'Dismissed' : (isUndefer ? 'Undeferred' : isRelease ? 'Released' : 'Archived')
        void runAction.then(() => {
          host.notify?.({ kind: 'success', message: `${verb} ${t.id}` })
          void feedReconcile(route)
        }).catch(e => {
          host.notify?.({ kind: 'error', message: panelErrorMessage(e) })
        })
        return
      }
      void openTaskChip({ id: t.id, kind: 'kanban', gatewayId: t.gateway, profile: t.profile, board: t.board, connectionId })
    }
  })
  return jsxs('div', {children: [
    panel,
    ideaPrompt && jsxs('div', {
      'data-session-idea-bar': '',
      style: { display: 'flex', alignItems: 'center', gap: 6, padding: '6px 12px', borderBottom: '1px solid var(--border)', fontSize: 12 },
      children: [
        jsx('input', {
          type: 'text',
          'data-session-idea-input': '',
          value: ideaPrompt.value,
          placeholder: ideaPrompt.lane ? `Idea for ${ideaPrompt.lane}…` : 'Record loop idea…',
          onChange: e => setIdeaPrompt(p => (p ? { ...p, value: e.target.value } : p)),
          onKeyDown: e => {
            if (e.key === 'Escape') { setIdeaPrompt(null); return }
            if (e.key === 'Enter' && ideaPrompt.value.trim() && !ideaPrompt.submitting) {
              setIdeaPrompt(p => (p ? { ...p, submitting: true } : p))
              void submitSessionIdea({ lane: ideaPrompt.lane, title: ideaPrompt.value }, route).then(ok => {
                setIdeaPrompt(ok ? null : p => (p ? { ...p, submitting: false } : p))
              })
            }
          },
          style: { flex: 1, height: 24, padding: '0 8px', borderRadius: 5, border: '1px solid var(--border)', background: 'transparent', color: 'var(--foreground)', fontSize: 12 }
        }),
        jsx('button', {
          type: 'button',
          disabled: ideaPrompt.submitting || !ideaPrompt.value.trim(),
          onClick: () => {
            setIdeaPrompt(p => (p ? { ...p, submitting: true } : p))
            void submitSessionIdea({ lane: ideaPrompt.lane, title: ideaPrompt.value }, route).then(ok => {
              setIdeaPrompt(ok ? null : p => (p ? { ...p, submitting: false } : p))
            })
          },
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', cursor: 'pointer', color: ACCENT_TEXT },
          children: ideaPrompt.submitting ? 'Saving…' : 'Save'
        }),
        jsx('button', {
          type: 'button',
          onClick: () => setIdeaPrompt(null),
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 6px', cursor: 'pointer' },
          children: '×'
        })
      ]
    }),
    process?.scope === scope && jsx(ProcessView, {
      target: process.target, route: process.route, onClose: () => setProcess(null)
    })
  ]})
}

export default {
  id: ID,
  name: 'Session Panel',
  register(ctx) {
    osApi = ctx?.os || null
    if (typeof window !== 'undefined') window.__sessionPanel = { active: true, version: VERSION, covers, ownsProgress, feedVouches, feedIsLive, cachedModel, showsDecision, clockRow, hostsQueue, requestRefresh }
    ctx.register({ id: 'panel', area: COMPOSER_AREAS.top, order: -30, render: () => jsx(Panel, {}) })
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const offFeed = typeof subscribe === 'function' ? subscribe(FEED_EVENT, onFeedEvent) : null
    const offSidebar = watchSidebar()
    const feedFirst = setTimeout(() => void feedPass(), 1_000)
    const feedTimer = setInterval(() => { if (typeof document === 'undefined' || !document.hidden) void feedPass() }, FEED_CATCHUP_MS)
    const onVisible = () => { if (typeof document !== 'undefined' && !document.hidden) void feedPass() }
    if (typeof document !== 'undefined') document.addEventListener?.('visibilitychange', onVisible)
    return () => {
      clearTimeout(feedFirst)
      clearInterval(feedTimer)
      if (typeof document !== 'undefined') document.removeEventListener?.('visibilitychange', onVisible)
      if (typeof offFeed === 'function') offFeed()
      offSidebar()
      if (typeof window !== 'undefined' && window.__sessionPanel?.version === VERSION) delete window.__sessionPanel
    }
  }
}
