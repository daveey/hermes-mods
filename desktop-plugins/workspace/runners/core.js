// Split from runners/view.js: core
import { host } from '@hermes/plugin-sdk'
import { createElement as h, useState } from 'react'



export const BAR =
  'inline-flex h-full items-center gap-1.5 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
export const POLL_OPEN_MS = 15000
// Closed too, so opening the panel always shows data at most 15s old. Cheap: the gateway
// serves a 5s cached build; nothing polls while the window is hidden.
export const POLL_CLOSED_MS = 15000
// Pushes (plugins/runners and plugins/throughput dashboards): `plugin.runners.fleet` carries a gateway's fleet when it
// changes (checked every 15 s there, a heartbeat every 60 s) and `plugin.throughput.snapshot` its throttle once a
// minute. While pushes from a route's gateway keep arriving (the last within PUSH_TRUST_MS) that route is not polled,
// only read every SAFETY_MS (inside the gateway's 5-minute interest window, so it keeps pushing); when they stop, the
// 15 s polls resume. A push is matched to a route by the gateway's `feed` id (host:pid, on every GET /v1/fleet answer)
// and the profile it was built for.
export const FLEET_EVENT = 'plugin.runners.fleet'
export const SNAPSHOT_EVENT = 'plugin.throughput.snapshot'
export const PUSH_TRUST_MS = 120000
export const SAFETY_MS = 240000
export const BACKOFF_MAX_MS = 300000
export const REQUEST_TIMEOUT_MS = 10000
export const SNAPSHOT_STALE_MS = PUSH_TRUST_MS
export const text = (v) => String(v ?? '').slice(0, 300)
const RANK = { ready: 0, stale: 1, unknown: 2, unavailable: 3, not_configured: 4 }

const routeKey = (r) => JSON.stringify([r.connectionId, r.targetProfile])

// Fleet data is primary-hub-only. Never discover owners by polling peer profiles.
export function deadline(promise, ms) {
  let timer
  return Promise.race([promise, new Promise((_, reject) => {
    timer = setTimeout(() => reject(Error('Runners request timed out')), ms)
  })]).finally(() => clearTimeout(timer))
}

export function createTransport(ctx, hostRef = host, clock = () => Date.now(), { timeoutMs = REQUEST_TIMEOUT_MS } = {}) {
  const routes = new Map()
  const connections = new Map()
  async function fetchRoute(route, force = false) {
    const key = routeKey(route)
    const s = routes.get(key) || { route, failures: 0, nextAt: 0 }
    routes.set(key, { ...s, route })
    if (!force && clock() < s.nextAt) return
    try {
      const body = await deadline(ctx.rest(
        `/v1/fleet?profile=${encodeURIComponent(route.targetProfile)}`,
        { connectionId: route.connectionId, timeoutMs }
      ), timeoutMs)
      if (body?.contract_version !== 1 || !body.gateways || !body.ci) throw Error('Invalid fleet response')
      const cur = routes.get(key) || {}
      routes.set(key, { route, body, at: clock(), fetchedAt: clock(), failures: 0, nextAt: 0, liveAt: cur.liveAt, pushHash: typeof body.hash === 'string' ? body.hash : undefined, dirty: false })
    } catch (e) {
      const failures = s.failures + 1
      const status = e?.status ?? e?.statusCode
      routes.set(key, {
        ...s, route, failures,
        error: status === 404 ? 'runners plugin not installed on this gateway' : text(e?.message || 'unreachable'),
        nextAt: clock() + Math.min(POLL_OPEN_MS * 2 ** (failures - 1), BACKOFF_MAX_MS)
      })
    }
  }
  async function pollConnection(id, list, force = false) {
    const s = routes.get(routeKey(list[0]))
    if (!force && s?.body && !s.dirty && clock() - (s.liveAt ?? -Infinity) < PUSH_TRUST_MS &&
        clock() - (s.fetchedAt ?? -Infinity) < SAFETY_MS) return
    await fetchRoute(list[0], force)
  }
  async function poll({ force = false } = {}) {
    const connectionId = await resolveFleetConnectionId(hostRef)
    const list = connectionId ? [{ connectionId, targetProfile: 'default' }] : []
    const keys = new Set(list.map(routeKey))
    for (const [k, s] of routes) if (!keys.has(k) && (!s.route.ciOnly || s.route.connectionId !== connectionId)) routes.delete(k)
    for (const id of connections.keys()) if (id !== connectionId) connections.delete(id)
    if (connectionId) {
      await pollConnection(connectionId, list, force)
      const ci = routes.get(routeKey(list[0]))?.body?.ci
      const profile = ci?.reason === 'owner_profile_mismatch' ? ci.owner_profile : null
      const owner = typeof profile === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(profile) && profile !== 'default'
        ? { connectionId, targetProfile: profile, ciOnly: true } : null
      for (const [key, s] of routes) if (s.route.ciOnly && (!owner || key !== routeKey(owner))) routes.delete(key)
      // One server-declared CI owner on the same hub, never discovery or scaler peer fan-out.
      if (owner) await pollConnection(connectionId, [owner], force)
    }
    return merge([...routes.values()], clock())
  }
  // One `plugin.runners.fleet` push: apply it to every route whose last answer came from that gateway process and
  // profile. True when it changed what the panel shows (the caller then re-renders from view()).
  function applyPush(p) {
    if (!p || typeof p.feed !== 'string') return false
    const now = clock()
    let changed = false
    for (const [key, s] of routes) {
      if (s.body?.feed !== p.feed || (s.body.profile || 'default') !== (p.profile || 'default')) continue
      if (p.fleet && p.fleet.contract_version === 1 && p.fleet.gateways && p.fleet.ci) {
        routes.set(key, { ...s, body: { ...p.fleet, feed: p.feed }, at: now, failures: 0, nextAt: 0, liveAt: now, pushHash: p.hash, dirty: false })
        changed = true
      } else if (p.heartbeat) {
        // The gateway's fleet is still the one we hold (same hash as our last answer or push): current again. Any
        // other hash means we missed a change: read it on the next poll.
        const same = !!s.pushHash && s.pushHash === p.hash
        routes.set(key, { ...s, liveAt: now, ...(same ? { at: now } : { dirty: true }) })
        changed = changed || same
      } else {
        routes.set(key, { ...s, liveAt: now, dirty: true }) // too big to push: read it on the next poll
      }
    }
    return changed
  }
  return { poll, routes, applyPush, view: () => merge([...routes.values()], clock()) }
}

// One transport per plugin ctx, not per mount. The status bar wraps each contribution in a
// fresh component type whenever its contribution list changes, so the chip remounts often;
// a per-mount transport forgot the CI owner and swept every profile on each remount.
const transports = new WeakMap()
export function transportFor(ctx) {
  let t = transports.get(ctx)
  if (!t) transports.set(ctx, (t = createTransport(ctx)))
  return t
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const repairSafeError = (message) => Object.assign(new Error(message), { safe: true })
const repairRouteKey = (r) => JSON.stringify([r.connectionId, r.mode, r.profile, r.targetProfile])
const ownerQueryKey = (o) => ['runners', 'owner', o.gateway_id, o.profile]
const ownerKey = (o) => JSON.stringify(ownerQueryKey(o))

function repairValidRoute(r) {
  return r &&
    ['connectionId', 'profile', 'targetProfile'].every((k) => typeof r[k] === 'string' && r[k].trim()) &&
    ['local', 'remote'].includes(r.mode)
}

function verifyEnvelope(value, route, expected, discovery = false) {
  const o = value?.meta?.owner
  if (
    value?.meta?.contract_version !== 1 ||
    !UUID.test(o?.gateway_id || '') ||
    o.profile !== route.targetProfile ||
    (expected &&
      (ownerKey(o) !== ownerKey(expected) ||
        (discovery ? o.owner_epoch < expected.owner_epoch : o.owner_epoch !== expected.owner_epoch)))
  )
    throw repairSafeError('Owner identity mismatch')
  if (value.error)
    throw repairSafeError(
      {
        not_found: 'Plugin unavailable',
        forbidden: 'Partial permissions',
        configuration_error: 'Configuration error',
        dependency_unavailable: 'Provider outage'
      }[value.error.code] || 'Source unavailable'
    )
  if (!value.data) throw repairSafeError('Invalid inventory response')
  return value
}

// Read-only route helper plus an explicitly retired repair-chat action.
export function createRepairClient(ctx, hostRef = host) {
  async function routes() {
    const list = await hostRef.profileRoutes()
    if (!Array.isArray(list) || list.some((r) => !repairValidRoute(r)))
      throw repairSafeError('Invalid owner route registry')
    return [...new Map(list.map((r) => [repairRouteKey(r), { ...r }])).values()]
  }
  async function request(input, path, options = {}, expected) {
    if (!repairValidRoute(input)) throw repairSafeError('Invalid owner route')
    const route = { ...input }, key = repairRouteKey(route)
    if (!(await routes()).some((r) => repairRouteKey(r) === key))
      throw repairSafeError('Owner gateway disconnected: route removed')
    const response = await ctx.rest(
      `/v1${path}${path.includes('?') ? '&' : '?'}profile=${encodeURIComponent(route.targetProfile)}`,
      { ...options, connectionId: route.connectionId, timeoutMs: 10000 }
    )
    if (!(await routes()).some((r) => repairRouteKey(r) === key))
      throw repairSafeError('Owner gateway disconnected: route changed')
    if (path === '/enrollment') {
      if (
        response?.contract_version !== 1 || response.profile !== route.targetProfile ||
        typeof response.enrolled !== 'boolean' || !Array.isArray(response.capabilities) ||
        (response.enrolled && !response.capabilities.includes('inventory'))
      )
        throw repairSafeError('Invalid enrollment response')
      return response
    }
    return verifyEnvelope(response, route, expected, path === '/inventory' && !options.method)
  }
  // Retired product path: current core has no durable create+first-turn
  // contract or per-lineage closed toolset pin. Never reserve, replay or open
  // an old repair chat (resuming it could silently grant the full toolset).
  const reason = 'Repair sessions retired: safe session-start API unavailable'
  async function openRepair() { throw repairSafeError(reason) }
  async function repair() { throw repairSafeError(reason) }
  async function prepare() { return { enabled: false, label: 'Repair sessions unavailable', reason, row: null } }
  return { prepare, repair, openRepair, request }
}

// Each section comes from the route that has the best view of it (ready > stale > ...).
// For gateways, an Aurora control-plane view (source === 'aurora', ready or stale) is authoritative
// over legacy SQLite replicas, which stay 'ready' with frozen 0-busy counts after cutover.
const gatewayAuthority = (s) => (s?.source === 'aurora' && (s.state === 'ready' || s.state === 'stale') ? 0 : 1)
const effectiveRank = (s) => (s.error ? Math.max(RANK[s.state] ?? 9, RANK.stale) : (RANK[s.state] ?? 9))

export function merge(sources, now = Date.now()) {
  const pick = (name) => {
    const options = sources
      .filter((s) => s.body?.[name] && (name !== 'gateways' || !s.route.ciOnly))
      .map((s) => ({ ...s.body[name], connectionId: s.route.connectionId, route: { ...s.route }, at: s.at, error: s.error }))
      .sort((a, b) =>
        (name === 'gateways' ? gatewayAuthority(a) - gatewayAuthority(b) : 0) ||
        effectiveRank(a) - effectiveRank(b) ||
        b.at - a.at)
    const best = options[0]
    if (!best) {
      const err = sources.find((s) => s.error)?.error
      return { state: 'unknown', reason: err || 'no gateway answered yet', machines: [] }
    }
    // Last-known data from a route that is now failing is shown, but marked stale.
    if (best.error) return { ...best, state: 'stale', reason: `last update ${ago(now - best.at)} · ${best.error}` }
    return best
  }
  return { gateways: withEvents(withOwnCaps(pick('gateways'), sources), sources), ci: pick('ci'), at: now }
}

// Only the gateway on the autoscaler's host has lifecycle events; every other one answers []. Take them from
// the freshest route that has any, so the timeline does not come and go with whichever gateway answered last.
function withEvents(section, sources) {
  const has = (g) => Array.isArray(g?.events) && g.events.length > 0
  const from = sources
    .filter((s) => has(s.body?.gateways))
    .sort((a, b) => gatewayAuthority(a.body.gateways) - gatewayAuthority(b.body.gateways) || (b.at || 0) - (a.at || 0))[0]
  if (!from) return section
  const g = from.body.gateways
  const machines = section.machines.filter((m) => m.state !== 'launching')
  const names = new Set(machines.map((m) => m.name))
  return { ...section, machines: [...machines, ...(g.machines || []).filter((m) => m.state === 'launching' && !names.has(m.name))],
    events: g.events, events_since: g.events_since, launch_ready_s: g.launch_ready_s }
}

// A gateway knows its own dispatcher cap; others only see the registry. Take each machine's
// local cap from the route that is that machine, so the view never flips between gateways.
function withOwnCaps(section, sources) {
  const own = new Map()
  for (const s of sources)
    for (const m of s.body?.gateways?.machines || [])
      if (m.me && m.slots_source === 'local') own.set(m.name, m.slots)
  if (!own.size) return section
  return {
    ...section,
    machines: section.machines.map((m) =>
      m.slots == null && own.has(m.name) ? { ...m, slots: own.get(m.name), slots_source: 'local' } : m)
  }
}

export function ago(ms) {
  const s = Math.max(0, Math.round(ms / 1000))
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`
}
export const isHub = (m) => m.name === 'hub' || (m.labels || []).includes('machine:hub')
export const isLaunching = (m) => m.state === 'launching' || holdWord(m) === 'enrolling'

const STALE_METRICS_WARN_S = 1800
const STALE_METRICS_BAD_S = 3600
const STUCK_DRAIN_IDLE_WARN_S = 900
const STUCK_DRAIN_IDLE_BAD_S = 2700
const STUCK_DRAIN_BUSY_WARN_S = 7200
const DISK_FREE_BAD_GB = 15
const DISK_FREE_WARN_GB = 30

function shortDuration(sec) {
  const s = Math.max(0, Math.round(sec))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  if (s < 48 * 3600) return `${Math.round(s / 3600)}h`
  return `${Math.round(s / 86400)}d`
}

function metricsAgeSeconds(m, now) {
  if (typeof m?.metrics_age_s === 'number' && Number.isFinite(m.metrics_age_s)) return Math.max(0, m.metrics_age_s)
  if (typeof m?.load?.age_s === 'number' && Number.isFinite(m.load.age_s)) return Math.max(0, m.load.age_s)
  const rawAt = m?.load?.at ?? m?.metrics?.at
  if (typeof rawAt === 'number' && Number.isFinite(rawAt)) {
    const atMs = rawAt > 0 && rawAt < 1e11 ? rawAt * 1000 : rawAt
    return Math.max(0, (now - atMs) / 1000)
  }
  if (typeof rawAt === 'string' && rawAt.trim()) {
    const parsed = Date.parse(rawAt)
    if (Number.isFinite(parsed)) return Math.max(0, (now - parsed) / 1000)
  }
  return null
}

const HEALTHY_SENTINEL = /^(ok|healthy|pass|passed|clear|none|false)$/i

function claimBlockedReason(m) {
  const direct = m?.claim_blocked_reason ?? m?.metadata?.claim_blocked_reason
  if (typeof direct === 'string' && direct.trim() && !HEALTHY_SENTINEL.test(direct.trim())) return direct.trim()
  const hg = m?.health_guard ?? m?.metadata?.health_guard
  if (typeof hg === 'string' && hg.trim() && !HEALTHY_SENTINEL.test(hg.trim())) return hg.trim()
  if (hg === false) return 'health guard failed'
  if (hg && typeof hg === 'object') {
    const badStatus = typeof hg.status === 'string' && /^(blocked|tripped|failed|unhealthy|error)$/i.test(hg.status.trim())
    if (hg.blocked === true || hg.claim_blocked === true || hg.ok === false || badStatus) {
      return String(hg.reason || hg.message || hg.status || 'health guard tripped').trim()
    }
  }
  return null
}

function claimHoldInfo(m) {
  const reason = m?.claim_hold_reason ?? m?.metadata?.claim_hold_reason
  if (typeof reason === 'string' && reason.trim() && !HEALTHY_SENTINEL.test(reason.trim())) return reason.trim()
  const amb = m?.ambiguous_claim_hold ?? m?.metadata?.ambiguous_claim_hold
  if (amb === true) return 'ambiguous claim hold'
  if (typeof amb === 'string' && amb.trim() && !HEALTHY_SENTINEL.test(amb.trim())) return amb.trim()
  if (amb && typeof amb === 'object') {
    if (amb.active === false || amb.held === false) return null
    const msg = String(amb.reason || amb.message || '').trim()
    const hasReason = Boolean(msg && !HEALTHY_SENTINEL.test(msg))
    if (amb.active === true || amb.held === true || hasReason) {
      return hasReason ? msg : 'ambiguous claim hold'
    }
  }
  return null
}

function claimErrorsInfo(m) {
  const ce = m?.claim_errors ?? m?.metadata?.claim_errors
  if (typeof ce === 'number' && Number.isFinite(ce) && ce >= 2) {
    const count = Math.round(ce)
    return { count, reason: `${count} repeated claim errors` }
  }
  if (Array.isArray(ce) && ce.length >= 2) {
    const last = ce[ce.length - 1]
    const tail = typeof last === 'string' && last.trim() ? `: ${last.trim()}` : (last && typeof last === 'object' && (last.error || last.reason) ? `: ${last.error || last.reason}` : '')
    return { count: ce.length, reason: `${ce.length} repeated claim errors${tail}` }
  }
  if (ce && typeof ce === 'object') {
    const rawCount = typeof ce.count === 'number' ? ce.count : (typeof ce.consecutive === 'number' ? ce.consecutive : 0)
    if (Number.isFinite(rawCount) && rawCount >= 2) {
      const count = Math.round(rawCount)
      const tail = ce.last_error || ce.reason || ce.message
      return { count, reason: `${count} repeated claim errors${tail ? `: ${String(tail).trim()}` : ''}` }
    }
  }
  return null
}

export function workerTroubles(m, now = Date.now()) {
  if (!m || m.state === 'stopped' || m.state === 'asleep' || m.state === 'unknown' || isLaunching(m)) return []
  const troubles = []
  const blocked = claimBlockedReason(m)
  if (blocked) troubles.push({ kind: 'claim_blocked', severity: 'bad', badge: 'CLAIM BLOCKED', detail: `claim blocked: ${text(blocked)}` })
  const hold = claimHoldInfo(m)
  if (hold) troubles.push({ kind: 'claim_hold', severity: 'bad', badge: 'CLAIM HOLD', detail: `claim hold: ${text(hold)}` })
  const errs = claimErrorsInfo(m)
  if (errs) troubles.push({ kind: 'claim_errors', severity: 'bad', badge: `CLAIM ERR ×${errs.count}`, detail: text(errs.reason) })
  if (m.state === 'draining' && typeof m.hold_at === 'number' && Number.isFinite(m.hold_at)) {
    const drainAgeS = Math.max(0, (now - m.hold_at) / 1000)
    const busyCount = canonicalMachine(m) ? m.busy_slots : Array.isArray(m.running) ? m.running.length : 0
    const reasonSuffix = m.hold_reason ? `: ${text(m.hold_reason)}` : ''
    if (busyCount === 0 && drainAgeS >= STUCK_DRAIN_IDLE_WARN_S) {
      const dur = shortDuration(drainAgeS)
      troubles.push({
        kind: 'stuck_draining',
        severity: drainAgeS >= STUCK_DRAIN_IDLE_BAD_S ? 'bad' : 'warn',
        badge: `STUCK DRAIN ${dur}`,
        detail: `stuck draining (${dur} idle)${reasonSuffix}`
      })
    } else if (busyCount > 0 && drainAgeS >= STUCK_DRAIN_BUSY_WARN_S) {
      const dur = shortDuration(drainAgeS)
      troubles.push({
        kind: 'stuck_draining',
        severity: 'warn',
        badge: `DRAIN ${dur}`,
        detail: `draining ${dur} (${busyCount} card${busyCount === 1 ? '' : 's'} still finishing)${reasonSuffix}`
      })
    }
  }
  const ageS = metricsAgeSeconds(m, now)
  const metricsStale = ageS != null && ageS > STALE_METRICS_WARN_S
  const severelyStale = m.state === 'active' && metricsStale
  if (severelyStale) {
    const dur = shortDuration(ageS)
    troubles.push({
      kind: 'stale_metrics',
      severity: ageS > STALE_METRICS_BAD_S ? 'bad' : 'warn',
      badge: `STALE ${dur}`,
      detail: `metrics stale (${dur} old)`
    })
  }
  const diskFree = typeof m.load?.disk_free_gb === 'number'
    ? m.load.disk_free_gb
    : (typeof m.metrics?.disk_free_gb === 'number' ? m.metrics.disk_free_gb : null)
  if (!metricsStale && diskFree != null && Number.isFinite(diskFree) && diskFree < DISK_FREE_WARN_GB) {
    const sev = diskFree < DISK_FREE_BAD_GB ? 'bad' : 'warn'
    const gb = Math.round(diskFree)
    const fmt = diskFree.toFixed(1).replace(/\.0$/, '')
    troubles.push({
      kind: 'low_disk',
      severity: sev,
      badge: `DISK ${gb}G`,
      detail: `low disk: ${fmt} GB free (< ${sev === 'bad' ? DISK_FREE_BAD_GB : DISK_FREE_WARN_GB} GB)`
    })
  }
  troubles.sort((a, b) => (a.severity === 'bad' ? 0 : 1) - (b.severity === 'bad' ? 0 : 1))
  return troubles
}

export function workerTroubleSummary(m, now = Date.now()) {
  const troubles = workerTroubles(m, now)
  if (!troubles.length) return null
  return {
    severity: troubles[0].severity,
    badge: troubles[0].badge,
    troubles,
    tooltip: troubles.map((t) => t.detail).join(' · ')
  }
}

// Reference clock for per-worker staleness/drain-age checks: evaluate against when the gateway
// snapshot was actually captured so a paused window or backing-off poll never paints healthy
// workers with false per-worker STALE badges.
export function gatewaySnapshotNow(view, now = Date.now()) {
  const gwAt = view?.gateways?.at
  if (typeof gwAt === 'number' && Number.isFinite(gwAt)) return Math.min(now, gwAt)
  const viewAt = view?.at
  if (typeof viewAt === 'number' && Number.isFinite(viewAt)) return Math.min(now, viewAt)
  return now
}

// Canonical counts are independent of the separately fetched clickable card details.
export const canonicalMachine = m => m.slots_source === 'fleet-capacity/v1'
export const busySlots = m => canonicalMachine(m) ? m.busy_slots : m.running.length

export const TROUBLE_SPARKLINE_HOURS = 12
const HOUR_MS = 3_600_000

export function problematicWorkerCount(view, now = view?.at ?? Date.now()) {
  const g = (view?.gateways?.machines || []).filter((m) => m.state !== 'stopped' && !isLaunching(m))
  const troubleNow = gatewaySnapshotNow(view, now)
  return g.filter((m) => m.state === 'lost' || workerTroubleSummary(m, troubleNow) != null).length
}

/**
 * 12-item hourly series (oldest -> newest) of problematic worker counts.
 * Past buckets come from `view.gateways.trouble_history` (when provided by the backend),
 * left-padded with zeros to 12 items; the newest bucket always reflects the live count.
 */
export function workerTroubleSeries(view, now = view?.at ?? Date.now()) {
  const current = problematicWorkerCount(view, now)
  const raw = Array.isArray(view?.gateways?.trouble_history) ? view.gateways.trouble_history : []
  const nowHour = Math.floor(now / HOUR_MS) * HOUR_MS
  const counts = raw
    .slice(-TROUBLE_SPARKLINE_HOURS)
    .map((item) => {
      if (typeof item === 'number' && Number.isFinite(item)) return Math.max(0, Math.round(item))
      if (item && typeof item === 'object' && typeof item.count === 'number' && Number.isFinite(item.count)) {
        return Math.max(0, Math.round(item.count))
      }
      return 0
    })
  while (counts.length < TROUBLE_SPARKLINE_HOURS) counts.unshift(0)
  counts[TROUBLE_SPARKLINE_HOURS - 1] = current
  return counts.map((count, i) => ({
    at: nowHour - (TROUBLE_SPARKLINE_HOURS - 1 - i) * HOUR_MS,
    count
  }))
}

export function summarize(view, throttle = null, now = view?.at ?? Date.now()) {
  // A stopped machine (held and off) has no capacity: it is left out of every slot total.
  const g = (view.gateways.machines || []).filter((m) => m.state !== 'stopped' && !isLaunching(m)), c = view.ci.machines || []
  const canonical = view.gateways.capacity_schema === 'fleet-capacity/v1'
  const gBusy = canonical ? view.gateways.total_busy_slots : g.reduce((n, m) => n + busySlots(m), 0)
  const gSlots = canonical ? view.gateways.online_worker_slots : g.reduce((n, m) => n + (m.slots ?? m.running.length), 0)
  const slots = c.flatMap((m) => m.slots)
  const cBusy = slots.filter((s) => s.state === 'busy').length
  const cOffline = slots.filter((s) => s.state === 'offline').length
  const lost = g.filter((m) => m.state === 'lost').length
  const troubleNow = gatewaySnapshotNow(view, now)
  const troubledBad = g.filter((m) => workerTroubleSummary(m, troubleNow)?.severity === 'bad').length
  const troubledWarn = g.filter((m) => workerTroubleSummary(m, troubleNow)?.severity === 'warn').length
  const unknown = [view.gateways, view.ci].some((s) => s.state !== 'ready' && s.state !== 'not_configured')
  const gWaiting = typeof view.gateways.waiting === 'number' ? view.gateways.waiting : null
  // Status-bar meters: the hub's card slots and the worker gateways' card slots. A machine
  // without a slot cap (pinned-only Macs) has no capacity to fill, so it is left out.
  const capped = g.filter((m) => typeof m.slots === 'number' && m.slots > 0)
  const hub = capped.filter(isHub), workers = capped.filter((m) => !isHub(m))
  // `usable`: slots a token or pacing limit leaves startable (all of them when no limit is known).
  // Present only with throttle data, so a view without the throughput plugin keeps its old shape.
  const meter = (ms) => ({
    busy: ms.reduce((n, m) => n + busySlots(m), 0),
    slots: ms.reduce((n, m) => n + m.slots, 0),
    ...(canonical ? { usable: ms.reduce((n, m) => n + m.schedulable_slots, 0) }
      : throttle ? { usable: ms.reduce((n, m) => n + (slotLimit(m, limitRow(throttle, m.name))?.allowed ?? m.slots), 0) } : {})
  })
  return {
    gBusy, gSlots, gWaiting, cBusy, cSlots: slots.length, cOffline, lost,
    troubled: troubledBad + troubledWarn,
    hub: meter(hub), workers: meter(workers),
    tone: lost || troubledBad ? 'bad' : unknown || troubledWarn ? 'warn' : gBusy + cBusy ? 'good' : 'muted'
  }
}

// ── token throttle and pacing: slots a limit will not let run ────────────────────────────────────────────
// GET/PUT /api/plugins/throughput/v1/throttle (plugins/throughput: throttle.py, slots.py). `slots.gateways[name]`
// carries each gateway's token cost per slot and `allowed`, the slots its share of the token cap pays for.
// Slots beyond `allowed` are crossed out; pacing shows as text (pools paced, card starts held), not as slots. Without the throughput plugin (or with an
// older one) there is no `slots` and nothing is crossed out.
export const THROTTLE_PATH = '/api/plugins/throughput/v1/throttle'

export function pickHubConnectionId(list) {
  const items = Array.isArray(list)
    ? list.map((g) => (typeof g === 'string' ? { id: g } : g)).filter((g) => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find((g) => g.id === 'hermes-hub')
  if (exact) return exact.id
  const named = items.find(
    (g) => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' && /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`)
  )
  return named ? named.id : null
}

export async function resolveFleetConnectionId(hostRef = host, win = globalThis.window) {
  try {
    const fromGws = pickHubConnectionId(hostRef?.state?.gateways?.get?.())
    if (fromGws) return fromGws
  } catch {}
  try {
    const conns = win?.hermesDesktop?.connections
    if (Array.isArray(conns)) {
      const hit = pickHubConnectionId(conns)
      if (hit) return hit
    } else if (Array.isArray(conns?.list)) {
      const hit = pickHubConnectionId(conns.list)
      if (hit) return hit
    } else if (typeof conns?.list === 'function') {
      const listed = await deadline(Promise.resolve(conns.list()), 250)
      const hit = pickHubConnectionId(Array.isArray(listed) ? listed : listed?.connections)
      if (hit) return hit
    }
  } catch {}
  // Legacy SDKs expose the local connection inventory only through routes.
  // Select a named hub from that inventory; never poll any peer/profile.
  try {
    if (typeof hostRef?.profileRoutes === 'function') {
      const routes = await deadline(Promise.resolve(hostRef.profileRoutes()), 250)
      const hit = pickHubConnectionId(Array.isArray(routes)
        ? routes.map((r) => ({ id: r?.connectionId, mode: r?.mode })) : [])
      if (hit) return hit
    }
  } catch {}
  return null
}
export async function bridge(path, opts = {}) {
  const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!api) throw new Error('Hermes desktop bridge unavailable')
  if (opts && opts.connectionId) return api({ path, timeoutMs: REQUEST_TIMEOUT_MS, ...opts })
  let activeId
  try { activeId = host.activeConnectionId?.() || host.state?.connectionId?.get?.() || undefined } catch { activeId = undefined }
  const hubId = await resolveFleetConnectionId()
  if (hubId && hubId !== activeId) {
    const method = String(opts?.method || 'GET').toUpperCase()
    try {
      return await api({ path, timeoutMs: REQUEST_TIMEOUT_MS, ...opts, connectionId: hubId })
    } catch (err) {
      // Never retry a state-mutating write on another gateway: a timeout/5xx may have already landed on the hub.
      if (method !== 'GET') throw err
      const status = err?.status ?? err?.statusCode
      const msg = String(err?.message || '')
      if (status === 400 || status === 409 || status === 422 || /^(400|409|422)\b/.test(msg)) throw err
    }
  }
  return api({ path, timeoutMs: REQUEST_TIMEOUT_MS, ...opts, ...(activeId ? { connectionId: activeId } : {}) })
}

export const limitRow = (throttle, name) => throttle?.slots?.gateways?.[name] || null

export function fmtTokens(n) {
  if (typeof n !== 'number' || !isFinite(n)) return '–'
  return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(Math.round(n))
}

// How many of a machine's slots its share of the token cap pays for. null = the throttle limits nothing here.
// The pacing governor is not turned into slots: its per-machine limits are not published (plugins/throughput/slots.py).
export function slotLimit(m, row) {
  if (canonicalMachine(m) || !row || typeof row.allowed !== 'number' || typeof m.slots !== 'number') return null
  const allowed = Math.max(0, Math.min(m.slots, Math.floor(row.allowed)))
  const why = `token throttle allows ${allowed} of ${m.slots} slots here: ${fmtTokens((row.cap_per_s || 0) * 60)} tok/min share ÷ ${fmtTokens((row.tokens_per_slot_per_s || 0) * 60)} per slot${row.enforced === false ? ' (estimate; that gateway enforces its own count)' : ''}`
  return { allowed, throttled: Math.max(0, m.slots - allowed), why }
}

// The cap line: what caps the fleet (a person's cap, the subscription budget, or nothing), the fleet rate, this
// gateway's open slots, pacing. `user_cap_per_s` and `slot_gate` come from a throughput plugin with the slot gate.
export function throttleLine(throttle) {
  if (!throttle) return ''
  const capPS = typeof throttle.cap_per_s === 'number' ? throttle.cap_per_s : null
  const userPS = typeof throttle.user_cap_per_s === 'number' ? throttle.user_cap_per_s : null
  const budgetPS = typeof throttle.budget?.budget_per_s === 'number' ? throttle.budget.budget_per_s : null
  const by = capPS == null ? '' : userPS != null && userPS <= capPS + 1e-6 ? ' (yours)' : budgetPS != null ? ' (budget)' : ''
  const head = capPS == null ? 'No token cap' : capPS <= 0 ? 'Cap 0 · holding every call' : `Cap ${fmtTokens(capPS * 60)} tok/min${by}`
  const budget = budgetPS != null && capPS != null && capPS > 0 && Math.abs(budgetPS - capPS) > 1e-6 ? ` · budget ${fmtTokens(budgetPS * 60)}` : ''
  const rate = typeof throttle.rate_per_s === 'number' ? ` · fleet ${fmtTokens(throttle.rate_per_s * 60)} tok/min` : ''
  const g = throttle.slot_gate
  const gate = g && typeof g.allowed === 'number'
    ? ` · here ${typeof g.running === 'number' ? g.running : '?'}/${g.allowed} slots${typeof g.per_slot_per_s === 'number' ? ` at ${fmtTokens(g.per_slot_per_s * 60)}/slot` : ' (unmeasured)'}` : ''
  const paced = (throttle.pools || []).filter((x) => x.pacing === 'paced' || x.pacing === 'held')
    .map((x) => `${x.provider} ${x.pacing}${x.pacing === 'paced' && typeof x.pacing_factor === 'number' ? ` ${Math.round(x.pacing_factor * 100)}%` : ''}`)
  const held = throttle.slots?.pacing?.held_starts
  const holds = typeof held === 'number' && held > 0
    ? ` · ${held} card start${held === 1 ? '' : 's'} held by pacing in the last ${Math.round((throttle.slots.pacing.window_s || 300) / 60)} min` : ''
  return `${head}${budget}${rate}${gate}${paced.length ? ` · pacing: ${paced.join(', ')}` : ''}${holds}`
}

// Thousands of tokens per minute typed in the cap field: '150' or '150k' = 150k, '1.5m' = 1.5M; '' = no cap.
export function parseCapK(raw) {
  const s = String(raw ?? '').trim().toLowerCase()
  if (s === '' || s === 'off' || s === 'none') return null
  const m = s.match(/^([0-9]+(?:\.[0-9]+)?)\s*([km]?)$/)
  if (!m) return undefined
  return Number(m[1]) * (m[2] === 'm' ? 1e6 : 1e3)
}

// A person's token cap for the whole fleet, in thousands of tokens per minute. Enter (or leaving the field) sets
// it; "No cap" removes it (the subscription budget alone then caps). onThrottle receives tokens/min or null.
export function ThrottleBar({ throttle, onThrottle, error }) {
  const [draft, setDraft] = useState(null)
  const [bad, setBad] = useState(false)
  if (!throttle) return null
  const userPS = typeof throttle.user_cap_per_s === 'number' ? throttle.user_cap_per_s : null
  const shown = userPS == null ? '' : String(Math.round(userPS * 60 / 1000))
  const commit = () => {
    if (draft == null) return
    const v = parseCapK(draft)
    if (v === undefined) { setBad(true); return }
    setBad(false); setDraft(null)
    const same = v == null ? userPS == null : userPS != null && Math.abs(userPS * 60 - v) < 500
    if (!same) onThrottle?.(v)
  }
  return h('div', { className: 'hermes-fleet-throttle', 'data-slot': 'runners-throttle' },
    h('label', { className: 'hermes-fleet-throttle-cap' }, 'Token cap ',
      h('input', {
        type: 'text', inputMode: 'decimal', size: 6, placeholder: 'none', value: draft ?? shown, disabled: !onThrottle,
        'aria-label': 'Fleet token cap, thousands of tokens per minute', 'aria-invalid': bad ? 'true' : undefined,
        onChange: (e) => setDraft(e.target.value), onBlur: commit,
        onKeyDown: (e) => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') { setDraft(null); setBad(false) } }
      }), 'k tok/min'),
    h('button', { type: 'button', className: 'hermes-fleet-throttle-off', disabled: !onThrottle || userPS == null, onClick: () => { setDraft(null); setBad(false); onThrottle?.(null) } }, 'No cap'),
    h('span', { className: 'hermes-fleet-throttle-text' }, bad ? 'Type thousands of tokens per minute, e.g. 150 or 1.5m' : throttleLine(throttle)),
    error ? h('span', { className: 'hermes-fleet-warning' }, `⚠ ${text(error)}`) : null)
}
export const SLOT_TITLE = { busy: 'busy', idle: 'free', offline: 'offline', unknown: 'state unknown' }
export function Slot({ state, title, onClick, onMouseEnter, slotId, throttled }) {
  return h(onClick ? 'button' : 'span', {
    type: onClick ? 'button' : undefined,
    className: `hermes-fleet-slot is-${state}${throttled ? ' is-throttled' : ''}`,
    'data-throttled': throttled ? 'true' : undefined,
    title, 'aria-label': title, onClick, onMouseEnter,
    'data-runner-slot': slotId || undefined
  })
}

// CPU as load per core when the core count is known; RAM used; disk free. Grey when absent, "N min old" when stale.
export function loadParts(load, now = Date.now()) {
  if (!load) return null
  const parts = []
  if (typeof load.cpu_load1 === 'number')
    parts.push(load.cpus
      ? { key: 'cpu', label: 'CPU', pct: Math.min(100, Math.round((100 * load.cpu_load1) / load.cpus)), text: `${Math.round((100 * load.cpu_load1) / load.cpus)}%` }
      : { key: 'cpu', label: 'load', pct: null, text: String(load.cpu_load1) })
  if (typeof load.mem_used_pct === 'number')
    parts.push({ key: 'ram', label: 'RAM', pct: Math.round(load.mem_used_pct), text: `${Math.round(load.mem_used_pct)}%` })
  if (typeof load.disk_free_gb === 'number') {
    const used = load.disk_total_gb ? Math.round(100 * (1 - load.disk_free_gb / load.disk_total_gb)) : null
    parts.push({ key: 'disk', label: 'Disk', pct: used, text: `${Math.round(load.disk_free_gb)} GB free` })
  }
  if (!parts.length) return null
  return { parts, stale: load.stale ? `${ago(now - load.at).replace(' ago', '')} old` : null }
}


export function openCard(run) {
  const hook = globalThis.__hermesKanbanOpenTask
  if (typeof hook === 'function' && hook(run.task, run.board, null) !== false) return
  host.navigate?.('/kanban')
}

// Column headers for the gateway grid: the unit of each number lives here, not in every row.
const GW_COLS = [
  ['name', 'Machine'], ['slots', 'Slots'],
  ['waiting', 'Waiting', 'Unleased ready cards that match this machine and need a slot here'],
  ['ineligible', "Can't run", 'Unleased ready cards whose placement, skills or pins do not match this machine'],
  ['cpu', 'CPU', '1-min load ÷ cores'], ['ram', 'RAM', 'Memory in use'], ['disk', 'Disk free'],
  ['tok', 'Tok/slot', 'In+out tokens per busy slot per minute, last 15 min'],
  ['count', 'Busy'], ['info', '']
]
export function GatewayHead() {
  return h('div', { className: 'hermes-fleet-cols' },
    ...GW_COLS.map(([k, label, title]) => h('span', { key: k, 'data-col': k, title }, label)))
}

// One grid cell per meter, so the bars and numbers line up under their header whatever the value.
export function MeterCell({ k, v, staleMetrics, diskSeverity }) {
  if (staleMetrics) {
    return h('span', {
      className: 'hermes-fleet-cell hermes-fleet-meter is-stale is-trouble',
      'data-meter': k,
      title: `Metrics stale${v?.stale ? ` (${v.stale})` : ''} — not live`
    }, '–')
  }
  const p = v?.parts.find((x) => x.key === k)
  const diskCls = k === 'disk' && diskSeverity ? ` is-disk-${diskSeverity}` : ''
  const cls = `hermes-fleet-cell hermes-fleet-meter${v?.stale ? ' is-stale' : ''}${diskCls}`
  if (!p) return h('span', { className: `${cls} is-none`, 'data-meter': k, title: v ? undefined : 'load not reported' }, '–')
  const value = k === 'disk' ? p.text.replace(' free', '') : p.text
  const barTone = k === 'disk' && diskSeverity ? ` is-${diskSeverity}` : (p.pct >= 90 ? ' is-high' : '')
  return h('span', { className: cls, 'data-meter': k, title: `${p.label} ${p.text}${v.stale ? ` (${v.stale})` : ''}` },
    p.pct == null ? null : h('span', { className: `hermes-fleet-bar${barTone}` },
      h('span', { style: { width: `${p.pct}%` } })),
    h('span', { className: 'hermes-fleet-num' }, value))
}

// A held machine's word: the autoscaler holds a new machine while it enrolls ("worker-scaler: enrolling <id>: ..."),
// which is not a drain; any other hold is.
export function holdWord(m) {
  return m?.state === 'draining' && typeof m.hold_reason === 'string' && /^worker-scaler: enrolling\b/.test(m.hold_reason)
    ? 'enrolling' : m?.state
}
