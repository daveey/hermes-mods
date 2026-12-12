import { host } from '@hermes/plugin-sdk'
// Inbox consumes the runners plugin's fleet projection (GET /api/plugins/runners/v1/fleet, which
// serves Aurora CP GET /v1/views/fleet as `fleet-capacity/v1`). This module only validates and
// renames fields: slot counts, eligibility and trouble come from the contract, never from lane caps.
const FLEET_PATH = '/api/plugins/runners/v1/fleet?profile=default'
const SCHEMA = 'fleet-capacity/v1'
const MIN_GAP_MS = 5_000
const MAX_SNAPSHOT_AGE_MS = 30_000 // same bound runners applies when it builds the section

export const EMPTY_FLEET = Object.freeze({ available: false, reason: 'not_loaded', workers: [], totals: null })

const unavailable = reason => ({ available: false, reason, workers: [], totals: null })
const count = v => (Number.isSafeInteger(v) && v >= 0 ? v : null)

/** Pure projection of a /v1/fleet body. Anything not canonical is unavailable, not guessed. */
export function projectFleet(body, nowMs = Date.now()) {
  const g = body?.gateways
  if (body?.contract_version !== 1 || !g || typeof g !== 'object') return unavailable('invalid_response')
  if (g.capacity_schema !== SCHEMA) return unavailable('capacity_schema_unsupported')
  if (g.state !== 'ready') return unavailable(typeof g.reason === 'string' && g.reason ? g.reason : `fleet_${String(g.state)}`)
  // runners may serve a cached `ready` section for a while; the producer snapshot time is the truth.
  const producerMs = Date.parse(g.snapshot_at)
  if (!Number.isFinite(producerMs) || Math.abs(nowMs - producerMs) > MAX_SNAPSHOT_AGE_MS) return unavailable('fleet_capacity_stale')
  const totals = {
    busy: count(g.total_busy_slots),
    schedulable: count(g.total_schedulable_slots),
    free: count(g.total_free_schedulable_slots),
    online: count(g.online_worker_slots),
    unmatchedReady: count(g.unmatched_ready_cards)
  }
  if (totals.busy === null || totals.schedulable === null) return unavailable('capacity_incomplete')
  const workers = []
  for (const m of Array.isArray(g.machines) ? g.machines : []) {
    if (m?.slots_source !== SCHEMA) continue
    const busy = count(m.busy_slots)
    const schedulable = count(m.schedulable_slots)
    if (typeof m.name !== 'string' || !m.name || busy === null || schedulable === null) continue
    workers.push({
      name: m.name,
      busy,
      schedulable,
      waiting: count(m.waiting),
      troubleReason: typeof m.trouble_reason === 'string' && m.trouble_reason ? m.trouble_reason : null
    })
  }
  return { available: true, reason: null, workers, totals, expiresAt: producerMs + MAX_SNAPSHOT_AGE_MS }
}

export const workerLabel = w => `${w.name} ${w.busy}/${w.schedulable}${w.troubleReason ? ` (${w.troubleReason})` : ''}`

// Same hub selection as the runners plugin (resolveFleetConnectionId): SDK gateways, then the Desktop
// connection inventory, then legacy profile routes. Plugins cannot import each other, so this mirrors it.
function pickHub(list) {
  const items = Array.isArray(list)
    ? list.map(g => (typeof g === 'string' ? { id: g } : g)).filter(g => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find(g => g.id === 'hermes-hub')
  if (exact) return exact.id
  return items.find(g => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' && /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`))?.id || null
}
const settle = (p, ms) => Promise.race([Promise.resolve(p), new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), ms))])

async function hubConnectionId() {
  try { const id = pickHub(host.state.gateways?.get?.()); if (id) return id } catch {}
  try {
    const conns = typeof window !== 'undefined' ? window.hermesDesktop?.connections : null
    const listed = Array.isArray(conns) ? conns : Array.isArray(conns?.list) ? conns.list
      : typeof conns?.list === 'function' ? await settle(conns.list(), 250) : null
    const id = pickHub(Array.isArray(listed) ? listed : listed?.connections)
    if (id) return id
  } catch {}
  try {
    if (typeof host.profileRoutes === 'function') {
      const routes = await settle(host.profileRoutes(), 250)
      const id = pickHub(Array.isArray(routes) ? routes.map(r => ({ id: r?.connectionId, mode: r?.mode })) : [])
      if (id) return id
    }
  } catch {}
  return null
}

/** Reader that writes the projection into `$fleet`; coalesces in-flight reads and rapid repeats. */
export function createFleetReader(ctx, $fleet, { now = Date.now } = {}) {
  const inflight = new Map() // resolved target -> promise: coalesce only reads of the same connection
  const lastAt = new Map() // resolved target -> time of last read start
  const expiry = new Map() // resolved target -> timer that retires an expired snapshot
  const cache = new Map() // resolved target -> last projection for that connection
  let seq = 0 // taken synchronously per call; only the newest call selects what is shown
  let shown // resolved target whose projection $fleet currently displays
  const show = key => { shown = key; $fleet.set(cache.get(key) ?? EMPTY_FLEET) }
  return async function refreshFleet(connectionId) {
    const mine = ++seq
    const target = (await hubConnectionId()) || connectionId || undefined
    const key = target ?? ''
    if (mine === seq && key !== shown) show(key) // never show another connection's capacity as live
    if (inflight.has(key)) return inflight.get(key)
    if (now() - (lastAt.get(key) ?? -Infinity) < MIN_GAP_MS) return $fleet.get()
    lastAt.set(key, now())
    const publish = next => {
      cache.set(key, next)
      if (shown === key) $fleet.set(next)
      clearTimeout(expiry.get(key))
      if (next.available) {
        // An accepted snapshot must not outlive its freshness bound while waiting for the next poll.
        const timer = setTimeout(() => {
          const stale = unavailable('fleet_capacity_stale')
          cache.set(key, stale)
          if (shown === key) $fleet.set(stale)
        }, Math.min(MAX_SNAPSHOT_AGE_MS, Math.max(0, next.expiresAt - now())))
        timer.unref?.()
        expiry.set(key, timer)
      }
    }
    const run = (async () => {
      try {
        const win = typeof window !== 'undefined' ? window : null
        const api = typeof win?.hermesDesktop?.api === 'function' ? win.hermesDesktop.api : ctx?.api
        if (typeof api !== 'function') throw new Error('bridge_unavailable')
        const body = await api({ path: FLEET_PATH, method: 'GET', timeoutMs: 8_000, ...(target ? { connectionId: target } : {}) })
        publish(projectFleet(body))
      } catch {
        publish(unavailable('fleet_read_failed'))
      }
      return $fleet.get()
    })().finally(() => { inflight.delete(key) })
    inflight.set(key, run)
    return run
  }
}
