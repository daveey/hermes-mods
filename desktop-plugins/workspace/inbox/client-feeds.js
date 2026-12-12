import { host } from '@hermes/plugin-sdk'
import { LOCAL, str } from './client-shared.js'

export const isHidden = () => typeof document !== 'undefined' && !!document.hidden

/** Run `tick` every `ms` while the window is visible, and `onShow` when it is shown again. Exported for tests. */
export function pollWhileVisible(ctx, tick, ms, onShow = tick) {
  ctx.setInterval(() => { if (!isHidden()) tick() }, ms)
  if (typeof document === 'undefined' || !document.addEventListener) return
  const onVis = () => { if (!isHidden()) onShow() }
  document.addEventListener('visibilitychange', onVis)
  ctx.onDispose?.(() => document.removeEventListener?.('visibilitychange', onVis))
}

function mergeByKey(answers, pickArray, mapEntry) {
  const seen = new Set()
  const out = []
  for (const ans of answers || []) {
    const list = pickArray(ans)
    for (const raw of Array.isArray(list) ? list : []) {
      const mapped = mapEntry(raw, ans)
      if (!mapped || !mapped.key || seen.has(mapped.key)) continue
      seen.add(mapped.key)
      out.push(mapped.value)
    }
  }
  return out
}

/** Flatten per-gateway answers into one list: unread first, then newest, deduped across gateways. */
export function mergeItems(answers) {
  return mergeByKey(
    answers,
    a => a?.items,
    (item, { gateway, profile }) => {
      const sid = str(item && item.session_id).trim()
      const key = str(item && item.key).trim() || sid
      if (!sid) return null
      return { key, value: { ...item, session_id: sid, gateway, profile: item.profile || profile || 'default' } }
    }
  ).sort((a, b) => Number(!!b.unread) - Number(!!a.unread) || Number(b.updated_at) - Number(a.updated_at))
}

/** Global deduplication key for an Aurora ask or card hold across gateways. */
export function askDedupeKey(ask) {
  if (!ask || typeof ask !== 'object') return ''
  const rawAsk = str(ask.ask_id).trim()
  const cardId = str(ask.card_id || (rawAsk.startsWith('card:') ? rawAsk.slice(5) : '')).trim()
  const realAsk = rawAsk && !rawAsk.startsWith('card:') ? rawAsk : ''
  const reqId = str(ask.requestId || ask.request_id || ask.id || '').trim()
  return realAsk || cardId || reqId
}

export function fmtStaleAge(lastSyncedAt, now = Date.now()) {
  if (!Number.isFinite(lastSyncedAt) || lastSyncedAt <= 0) return ''
  const sec = Math.max(0, Math.floor((now - lastSyncedAt) / 1000))
  if (sec < 60) return 'just now'
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`
  return `${Math.floor(sec / 3600)}h ago`
}

/** True when an ask originates from the shared Aurora CP feed (global across gateways). */
export function isAuroraAsk(ask) {
  if (!ask || typeof ask !== 'object') return false
  const src = str(ask.source || ask.target).trim().toLowerCase()
  return !src || src === 'aurora'
}

export function isAuthoritativeAuroraAnswer(ans, routed) {
  if (!ans || ans.failed || ans.asks_ok === false) return false
  if (ans.asks_configured === true) return true
  if (ans.asks_configured === false) return false
  return ans.gateway === routed || (Array.isArray(ans.asks) && ans.asks.some(isAuroraAsk))
}

/**
 * When at least one gateway in `answers` returned a live authoritative Aurora CP
 * ask list, drop stale cached Aurora asks carried by failed, unhealthy, or
 * not-yet-resolved gateway snapshots so resolved cards are never pinned alive by
 * an offline/timed-out secondary gateway.
 */
export function pruneStaleAuroraAsks(answers, { routed = LOCAL, liveGateways = null } = {}) {
  const list = Array.isArray(answers) ? answers : []
  const isLive = a => (!liveGateways || liveGateways.has(a.gateway)) && !a.failed && a.asks_ok !== false
  const hasAuthoritative = list.some(a => isLive(a) && isAuthoritativeAuroraAnswer(a, routed))
  if (!hasAuthoritative) return list
  return list.map(a => {
    if (isLive(a)) return a
    const asks = Array.isArray(a.asks) ? a.asks.filter(x => !isAuroraAsk(x)) : []
    return { ...a, asks }
  })
}

/** Flatten per-gateway Aurora asks, deduplicating globally by ask_id || card_id || requestId. */
export function mergeAsks(answers) {
  return mergeByKey(
    answers,
    a => a?.asks,
    (ask, { gateway, profile }) => {
      if (!ask || typeof ask !== 'object') return null
      const baseKey = askDedupeKey(ask)
      const sid = str(ask.session_id).trim()
      const dedupe = baseKey || (sid ? `${gateway}:${sid}` : '')
      if (!dedupe) return null
      return {
        key: dedupe,
        value: {
          ...ask,
          gateway: ask.gateway || gateway || LOCAL,
          profile: ask.profile || ask.owner?.profile || profile || 'default'
        }
      }
    }
  )
}

/** Flatten per-gateway active `pr` social sessions, deduped globally by session_id. */
export function mergeSocialSessions(answers) {
  return mergeByKey(
    answers,
    a => a?.social_sessions,
    (s, { gateway, profile }) => {
      if (!s || typeof s !== 'object') return null
      const sid = str(s.session_id || s.id).trim()
      if (!sid) return null
      return {
        key: sid,
        value: {
          ...s,
          session_id: sid,
          gateway: s.gateway || gateway || LOCAL,
          profile: s.profile || profile || 'default'
        }
      }
    }
  )
}

/** Owner route for an item on another gateway; null = the routed gateway. */
export function routeFor(item, routed, gateways) {
  const profile = item.profile || 'default'
  const gateway = item.gateway || routed
  if ((!item.gateway || item.gateway === routed) && profile === 'default') return null
  const kind = (gateways || []).find(g => g.id === gateway)?.kind
  return { connectionId: gateway, mode: kind === 'local' ? 'local' : 'remote', profile, targetProfile: profile }
}

export function restOpts(item, routed, extra = {}) {
  return item.gateway && item.gateway !== routed ? { ...extra, connectionId: item.gateway } : extra
}

/** REST path for an item action on its own profile (the gateway's root dashboard serves all profiles). */
export function itemPath(item, action) {
  const p = item.profile && item.profile !== 'default' ? `?profile=${encodeURIComponent(item.profile)}` : ''
  return `/items/${encodeURIComponent(item.session_id)}/${action}${p}`
}

/** A v4 UUID (crypto.randomUUID exists only in secure contexts). */
export function uuid() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const b = new Uint8Array(16)
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') crypto.getRandomValues(b)
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256)
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = Array.from(b, x => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

// Core's isUnroutedRestPath: the gateway has no such route (pre-fence runtime).
const unroutedRest = e => /no such api endpoint|endpoint is likely missing/i.test(str(e && e.message ? e.message : e))

/** One fenced session write, core's protocol (web_server_sessions.py::_mutate_session_request,
 *  desktop sdk setPersistedSessionHidden): read the session's mutation snapshot on the same
 *  connection, then PATCH with request_id + expected_revision (+ expected_generation). */
export async function patchSessionFenced(api, item, via, payload) {
  const profile = item.profile && item.profile !== 'default' ? item.profile : ''
  const q = profile ? `?profile=${encodeURIComponent(profile)}` : ''
  const path = `/api/sessions/${encodeURIComponent(item.session_id)}`
  let snap
  try {
    snap = await api({ ...via, path: `${path}/mutation-snapshot${q}` })
  } catch (e) {
    if (unroutedRest(e)) return api({ ...via, path: `${path}${q}`, method: 'PATCH', body: payload })
    throw e
  }
  const ok = n => Number.isSafeInteger(n) && n >= 0
  if (!snap || snap.exists !== true || !ok(snap.runtime_revision) || !ok(snap.runtime_generation)) {
    throw new Error('Session mutation snapshot unavailable')
  }
  const body = {
    ...payload,
    request_id: uuid(),
    expected_revision: snap.runtime_revision,
    expected_generation: snap.runtime_generation,
    ...(profile ? { profile } : {})
  }
  return api({ ...via, path: `${path}${q}`, method: 'PATCH', body })
}

export const routedGateway = () => {
  try {
    return host.activeConnectionId?.() || LOCAL
  } catch {
    return LOCAL
  }
}

export function gatewayIds() {
  const routed = routedGateway()
  const ids = (host.state.gateways?.get?.() ?? []).map(g => g.id)
  return ids.length < 2 ? [routed] : [routed, ...ids.filter(id => id !== routed)]
}

// The one gateway that owns central observation (loops, fleet): the primary hub, or null on a hub-less install.
export function pickHubConnectionId(list) {
  const items = Array.isArray(list)
    ? list.map(g => (typeof g === 'string' ? { id: g } : g)).filter(g => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find(g => g.id === 'hermes-hub')
  if (exact) return exact.id
  const named = items.find(g => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' &&
    /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`))
  return named ? named.id : null
}

export function hubGateway() {
  try { return pickHubConnectionId(host.state.gateways?.get?.() ?? []) } catch { return null }
}
