import { host } from '@hermes/plugin-sdk'
// Inbox consumes the runners plugin's fleet projection (GET /api/plugins/runners/v1/fleet, which
// serves Aurora CP GET /v1/views/fleet as `fleet-capacity/v1`). This module only validates and
// renames fields: slot counts, eligibility and trouble come from the contract, never from lane caps.
const FLEET_PATH = '/api/plugins/runners/v1/fleet?profile=default'
const SCHEMA = 'fleet-capacity/v1'
const MIN_GAP_MS = 5_000

export const EMPTY_FLEET = Object.freeze({ available: false, reason: 'not_loaded', workers: [], totals: null })

const unavailable = reason => ({ available: false, reason, workers: [], totals: null })
const count = v => (Number.isSafeInteger(v) && v >= 0 ? v : null)

/** Pure projection of a /v1/fleet body. Anything not canonical is unavailable, not guessed. */
export function projectFleet(body) {
  const g = body?.gateways
  if (body?.contract_version !== 1 || !g || typeof g !== 'object') return unavailable('invalid_response')
  if (g.capacity_schema !== SCHEMA) return unavailable('capacity_schema_unsupported')
  if (g.state !== 'ready') return unavailable(typeof g.reason === 'string' && g.reason ? g.reason : `fleet_${String(g.state)}`)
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
  return { available: true, reason: null, workers, totals }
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
  let inflight = null
  let lastAt = -Infinity
  let lastKey
  return function refreshFleet(connectionId) {
    if (inflight) return inflight
    inflight = (async () => {
      try {
        const win = typeof window !== 'undefined' ? window : null
        const api = typeof win?.hermesDesktop?.api === 'function' ? win.hermesDesktop.api : ctx?.api
        if (typeof api !== 'function') throw new Error('bridge_unavailable')
        const hub = await hubConnectionId()
        const target = hub || connectionId || undefined
        const key = hub || 'fallback'
        // Rate-limit per target so a newly resolved hub is never suppressed by an earlier spoke read.
        if (key === lastKey && now() - lastAt < MIN_GAP_MS) return $fleet.get()
        lastAt = now()
        lastKey = key
        const body = await api({ path: FLEET_PATH, method: 'GET', timeoutMs: 8_000, ...(target ? { connectionId: target } : {}) })
        $fleet.set(projectFleet(body))
      } catch {
        $fleet.set(unavailable('fleet_read_failed'))
      }
      return $fleet.get()
    })().finally(() => { inflight = null })
    return inflight
  }
}
