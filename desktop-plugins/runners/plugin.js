// Runners: machines with a fixed number of slots, and what is running in them.
// Gateway workers (card runs) and CI workers (GitHub Actions) from GET /v1/fleet.
import {
  host,
  useQuery,
  useQueryClient,
  STATUSBAR_AREAS,
  PALETTE_AREA,
  Popover,
  PopoverTrigger,
  PopoverContent,
  StatusDot
} from '@hermes/plugin-sdk'
import { createElement as h, createElement as grafanaElement, useState, useEffect, useMemo, useRef } from 'react'

// Desktop disk plugins are single-file modules (no relative imports). All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-worker-capacity'
export function grafanaDashboardUrl(base) {
  if (typeof base !== 'string' || !base.trim()) return null
  try {
    const url = new URL(base.trim())
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    return `${url.href.replace(/\/+$/, '')}/d/${GRAFANA_UID}?from=now-24h`
  } catch { return null }
}

let grafanaOs
export function GrafanaLink() {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let disposed = false
    Promise.resolve().then(() => globalThis.window?.hermesDesktop?.api({
      connectionId: 'local', method: 'GET', path: '/api/config'
    })).then(config => {
      if (!disposed) setUrl(grafanaDashboardUrl(config?.telemetry?.grafana_url))
    }).catch(() => { if (!disposed) setUrl(null) })
    return () => { disposed = true }
  }, [])
  if (!url) return null
  return grafanaElement('div', { style: { marginTop: 8, fontSize: 11, color: 'var(--ui-text-secondary)' } },
    grafanaElement('a', { href: url, 'data-grafana-dashboard': GRAFANA_UID,
      style: { textDecoration: 'underline', cursor: 'pointer' },
      onClick: async e => {
        e.preventDefault(); e.stopPropagation()
        try { setError(!await grafanaOs?.openExternal(url)) }
        catch { setError(true) }
      }
    }, 'Explore in Grafana ↗'),
    error ? grafanaElement('span', { role: 'alert', style: { marginLeft: 8 } }, 'Could not open browser') : null)
}
// End Grafana link


const BAR =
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
export const REQUEST_TIMEOUT_MS = 5000
export const SNAPSHOT_STALE_MS = PUSH_TRUST_MS
const text = (v) => String(v ?? '').slice(0, 300)
const RANK = { ready: 0, stale: 1, unknown: 2, unavailable: 3, not_configured: 4 }

function validRoute(r) {
  return r && ['connectionId', 'targetProfile'].every((k) => typeof r[k] === 'string' && r[k].trim())
}
const routeKey = (r) => JSON.stringify([r.connectionId, r.targetProfile])

// Re-fetch every profile of a connection at most this often once its CI owner is known.
export const DISCOVERY_MS = 300000

// Per-route last-known data and backoff. A failing route is skipped until its next
// allowed time (15s, 30s, 60s ... 5 min), so a dead network or gateway costs at most one
// request per backoff step, and its last data stays on screen marked stale.
//
// One request per connection per poll: the gateway section is machine-wide and only the
// owner profile serves CI (the others answer ci.state 'unavailable'), so asking every
// profile of a gateway returns the same data N times, and on a slow link the N requests
// time out together. Each connection polls one lead route: the CI owner, else `default`,
// else the first. All its routes are fetched (a discovery sweep) until a sweep has had an
// answer and the owner is known, every DISCOVERY_MS, and on the poll after the lead fails.
// While the lead is backing off, one healthy route keeps the gateway section fresh.
export function createTransport(ctx, hostRef = host, clock = () => Date.now()) {
  const routes = new Map()
  const connections = new Map()
  async function fetchRoute(route, force = false) {
    const key = routeKey(route)
    const s = routes.get(key) || { route, failures: 0, nextAt: 0 }
    routes.set(key, { ...s, route })
    if (!force && clock() < s.nextAt) return
    try {
      const body = await ctx.rest(
        `/v1/fleet?profile=${encodeURIComponent(route.targetProfile)}`,
        { connectionId: route.connectionId, timeoutMs: REQUEST_TIMEOUT_MS }
      )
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
    const now = clock()
    const c = connections.get(id) || { owner: null, sweptAt: -Infinity, answered: false, afterFailure: false }
    connections.set(id, c)
    const state = (r) => routes.get(routeKey(r))
    if (c.owner && !list.some((r) => routeKey(r) === c.owner)) c.owner = null
    const owner = c.owner && list.find((r) => routeKey(r) === c.owner)
    const byDefault = list.find((r) => r.targetProfile === 'default')
    const lead = owner || byDefault || list[0]
    // The lead's gateway is pushing this route's fleet: no request until the safety read (or a push says "changed").
    const ls = state(lead)
    if (!force && ls?.body && !ls.dirty && now - (ls.liveAt ?? -Infinity) < PUSH_TRUST_MS && now - (ls.fetchedAt ?? -Infinity) < SAFETY_MS) return
    // Until the owner is known, sweep every poll; if a sweep got answers but no profile
    // serves CI, settle on the lead and keep re-sweeping only every DISCOVERY_MS.
    const sweep = (!owner && !c.answered) || c.afterFailure || now - c.sweptAt >= DISCOVERY_MS
    const targets = [lead]
    if (sweep) {
      targets.splice(0, 1, ...list)
      c.sweptAt = now
      c.afterFailure = false
    } else if (state(lead)?.failures) {
      const healthy = [byDefault, ...list].find((r) => r && r !== lead && state(r)?.body && !state(r).failures)
      if (healthy) targets.push(healthy)
    }
    const before = new Map(targets.map((r) => [routeKey(r), state(r)]))
    await Promise.all(targets.map((r) => fetchRoute(r, force)))
    for (const r of targets) {
      const s = state(r)
      if (!s?.body || s.failures || s.at < now) continue // skipped (backoff), failed or old
      c.answered = true
      if (s.body.ci.state !== 'unavailable') c.owner ||= routeKey(r)
      else if (c.owner === routeKey(r) && s.body.ci.reason === 'owner_profile_mismatch') c.owner = null
    }
    // A new lead failure (not a backoff skip): the next poll asks the other profiles.
    if (!sweep && (state(lead)?.failures || 0) > (before.get(routeKey(lead))?.failures || 0)) c.afterFailure = true
  }
  async function poll({ force = false } = {}) {
    const list = (await hostRef.profileRoutes()).filter(validRoute)
    const keys = new Set(list.map(routeKey))
    for (const k of routes.keys()) if (!keys.has(k)) routes.delete(k)
    const groups = new Map()
    for (const r of list) groups.set(r.connectionId, [...(groups.get(r.connectionId) || []), r])
    for (const id of connections.keys()) if (!groups.has(id)) connections.delete(id)
    await Promise.all([...groups].map(([id, g]) => pollConnection(id, g, force)))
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

const ID_PATTERN = /^[a-z]{2,12}_[0-9a-f]{16,64}$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const repairSafeError = (message) => Object.assign(new Error(message), { safe: true })
const repairRouteKey = (r) => JSON.stringify([r.connectionId, r.mode, r.profile, r.targetProfile])
const ownerQueryKey = (o) => ['runners', 'owner', o.gateway_id, o.profile]
const ownerKey = (o) => JSON.stringify(ownerQueryKey(o))

function repairValidRoute(r) {
  return (
    r &&
    ['connectionId', 'profile', 'targetProfile'].every((k) => typeof r[k] === 'string' && r[k].trim()) &&
    ['local', 'remote'].includes(r.mode)
  )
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
  async function prepare() {
    return { enabled: false, label: 'Repair sessions unavailable', reason, row: null }
  }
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
      .filter((s) => s.body?.[name])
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

const isHub = (m) => m.name === 'hub' || (m.labels || []).includes('machine:hub')
const isLaunching = (m) => m.state === 'launching' || holdWord(m) === 'enrolling'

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
    const busyCount = Array.isArray(m.running) ? m.running.length : 0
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

export function summarize(view, throttle = null, now = view?.at ?? Date.now()) {
  // A stopped machine (held and off) has no capacity: it is left out of every slot total.
  const g = (view.gateways.machines || []).filter((m) => m.state !== 'stopped' && !isLaunching(m)), c = view.ci.machines || []
  const gBusy = g.reduce((n, m) => n + m.running.length, 0)
  const gSlots = g.reduce((n, m) => n + (m.slots ?? m.running.length), 0)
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
    busy: ms.reduce((n, m) => n + m.running.length, 0),
    slots: ms.reduce((n, m) => n + m.slots, 0),
    ...(throttle ? { usable: ms.reduce((n, m) => n + (slotLimit(m, limitRow(throttle, m.name))?.allowed ?? m.slots), 0) } : {})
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
      const listed = await conns.list()
      const hit = pickHubConnectionId(Array.isArray(listed) ? listed : listed?.connections)
      if (hit) return hit
    }
  } catch {}
  try {
    if (typeof hostRef?.profileRoutes === 'function') {
      const routes = await hostRef.profileRoutes()
      const hit = pickHubConnectionId(
        Array.isArray(routes) ? routes.map((r) => ({ id: r?.connectionId, mode: r?.mode })) : []
      )
      if (hit) return hit
    }
  } catch {}
  return null
}

async function bridge(path, opts = {}) {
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
  if (!row || typeof row.allowed !== 'number' || typeof m.slots !== 'number') return null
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

const SLOT_TITLE = { busy: 'busy', idle: 'free', offline: 'offline', unknown: 'state unknown' }

function Slot({ state, title, onClick, onMouseEnter, slotId, throttled }) {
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

function Meters({ load, now }) {
  const v = loadParts(load, now)
  if (!v) return h('span', { className: 'hermes-fleet-load is-none' }, 'load not reported')
  return h('span', { className: `hermes-fleet-load${v.stale ? ' is-stale' : ''}` },
    ...v.parts.map((p) => h('span', { key: p.key, className: 'hermes-fleet-meter', 'data-meter': p.key, title: `${p.label} ${p.text}` },
      `${p.label} `,
      p.pct == null ? null : h('span', { className: `hermes-fleet-bar${p.pct >= 90 ? ' is-high' : ''}` },
        h('span', { style: { width: `${p.pct}%` } })),
      ` ${p.text}`)),
    v.stale ? h('span', { className: 'hermes-fleet-meter' }, `(${v.stale})`) : null)
}

function openCard(run) {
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

function GatewayHead() {
  return h('div', { className: 'hermes-fleet-cols' },
    ...GW_COLS.map(([k, label, title]) => h('span', { key: k, 'data-col': k, title }, label)))
}

// One grid cell per meter, so the bars and numbers line up under their header whatever the value.
function MeterCell({ k, v, staleMetrics, diskSeverity }) {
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

function GatewayRow({ m, now, snapshotNow = now, limit, caps }) {
  const capRow = caps?.source?.limits.slots.find(row => row.slot === m.name)
  const lim = slotLimit(m, limit)
  const over = (i) => !!lim && i >= lim.allowed
  const free = m.slots == null ? 0 : Math.max(0, m.slots - m.running.length)
  const freeState = m.state === 'active' ? 'idle' : m.state === 'draining' ? 'draining' : 'unknown'
  const v = loadParts(m.load, snapshotNow)
  const trouble = workerTroubleSummary(m, snapshotNow)
  const staleMetrics = !!trouble?.troubles.some((t) => t.kind === 'stale_metrics')
  const diskTrouble = trouble?.troubles.find((t) => t.kind === 'low_disk') || null
  // A held machine that is still up or still holds a card. Once it is off ('stopped') it has no row: StoppedNote.
  const held = m.state === 'draining'
  const word = holdWord(m)
  const holdTail = word === 'enrolling' ? 'a new machine, takes cards once it passes its checks' : 'finishes running cards, takes no new ones'
  const drainNote = held
    ? m.hold_reason === undefined
      ? `${word}: reason unavailable (dashboard older than hold metadata); ${holdTail}`
      : `${word}: ${m.hold_reason ? text(m.hold_reason) : 'no reason recorded'} (held by ${m.hold_owner ? text(m.hold_owner) : m.hold_by ? text(m.hold_by) : 'unknown'}, ${typeof m.hold_at === 'number' ? ago(now - m.hold_at) : 'time unknown'}); ${holdTail}`
    : null
  const meta = [
    trouble ? trouble.tooltip : null,
    m.pinned_only ? 'pinned only' : null,
    m.slots == null ? 'slots not set' : m.slots_source === 'local' ? 'slots from local cap' : null,
    lim && lim.throttled ? `${lim.throttled} slot(s) crossed out: ${lim.why}` : null,
    drainNote || m.reason,
    staleMetrics ? null : (v ? (v.stale ? `load ${v.stale}` : null) : 'load not reported')
  ].filter(Boolean).join(' · ')
  // Flags and reasons are a small (i) at the end of the row; its tooltip is drawn by CSS from data-tip
  // (native title tooltips do not show inside the Desktop popover).
  return h('div', {
    className: `hermes-fleet-row is-${m.state}${trouble ? ` is-trouble is-trouble-${trouble.severity}` : ''}`,
    'data-machine': m.name,
    'data-trouble': trouble ? trouble.troubles.map((t) => t.kind).join(',') : undefined
  },
    h('span', { className: 'hermes-fleet-name' },
      trouble ? h('span', { className: `hermes-fleet-trouble-dot is-${trouble.severity}`, 'aria-hidden': 'true' }) : null,
      h('span', { className: 'hermes-fleet-machine-name' }, text(m.name)),
      trouble ? h('span', {
        className: `hermes-fleet-trouble-badge is-${trouble.severity}`,
        'data-trouble-badge': trouble.troubles[0].kind,
        title: trouble.tooltip
      }, trouble.badge) : null,
      drainNote ? h('span', { className: 'hermes-fleet-drain-label', title: drainNote }, word) : null),
    h('span', { className: 'hermes-fleet-slots' },
      ...m.running.map((r, i) => h(Slot, {
        key: `${r.board}/${r.task}`, state: m.state === 'lost' ? 'lost' : 'busy', throttled: over(i),
        title: `${r.task} · ${text(r.title)}\nboard ${r.board}${r.started_at ? ` · running ${ago(now - r.started_at * 1000)}` : ''}${over(i) ? `\nover the limit: ${lim.why}` : ''}`,
        onClick: () => openCard(r)
      })),
      ...Array.from({ length: free }, (_, i) => {
        const x = over(m.running.length + i)
        return h(Slot, { key: `free-${i}`, state: freeState, throttled: x, title: drainNote || (x ? `cannot start: ${lim.why}` : SLOT_TITLE[freeState]) })
      })),
    h('span', { className: 'hermes-fleet-cell hermes-fleet-waiting', title: m.waiting != null ? `${m.waiting} unleased ready card(s) for gateway-dispatched profiles match placement labels (including skill labels) on ${m.name}. Need a slot here; portable cards can also fit other machines. Does not include transient admission limits or machine availability.` : undefined }, m.waiting != null ? `${m.waiting}` : ''),
    h('span', { className: 'hermes-fleet-cell hermes-fleet-ineligible', title: m.ineligible != null ? `${m.ineligible} unleased ready card(s) for gateway-dispatched profiles cannot run here: placement labels, skill labels, machine pins or pinned-only policy do not match ${m.name}, or the card is another gateway's default-placement card that ${m.name} never picks up.` : undefined }, m.ineligible != null ? `${m.ineligible}` : ''),
    h(MeterCell, { k: 'cpu', v, staleMetrics }),
    h(MeterCell, { k: 'ram', v, staleMetrics }),
    h(MeterCell, { k: 'disk', v, staleMetrics, diskSeverity: diskTrouble?.severity || null }),
    h('span', {
      className: `hermes-fleet-cell hermes-fleet-tok${limit?.cost_source === 'measured' ? '' : ' is-none'}`,
      title: typeof limit?.tokens_per_slot_per_s === 'number'
        ? (limit.cost_source === 'measured' ? 'measured on this machine, last 15 min' : 'fleet median: too little run time here to measure')
        : 'not measured'
    }, typeof limit?.tokens_per_slot_per_s === 'number' ? fmtTokens(limit.tokens_per_slot_per_s * 60) : '–'),
    h('span', { className: 'hermes-fleet-count' },
      capRow ? h(CapEditor, { m, caps, row: capRow }) : m.slots == null ? `${m.running.length}` : `${m.running.length}/${m.slots}`),
    meta ? h('span', { className: 'hermes-fleet-info', role: 'img', tabIndex: 0, 'data-tip': meta, 'aria-label': `${text(m.name)}: ${meta}` }, 'i')
      : h('span', { className: 'hermes-fleet-info is-empty', 'aria-hidden': 'true' })
  )
}


function SlotRepair({ slot, route, repairClient, sourceError }) {
  const [prep, setPrep] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let cancel = false
    repairClient.prepare(route, slot, sourceError).then(
      (p) => { if (!cancel) setPrep(p) },
      (e) => { if (!cancel) setError(e?.safe ? e.message : 'Could not check repair status') }
    )
    return () => { cancel = true }
  }, [slot.id])
  return h('div', {
    className: 'hermes-fleet-pop', role: 'dialog', 'aria-label': `Actions for ${text(slot.runner)}`
  },
    h('div', { className: 'hermes-fleet-pop-title' }, text(slot.runner)),
    h('button', {
      type: 'button',
      'data-repair-action': slot.id || '',
      'data-repair-ready': prep ? '1' : '0',
      disabled: !prep?.enabled || busy,
      title: prep?.reason || prep?.label || 'Checking repair status',
      onClick: async () => {
        if (!prep?.enabled || busy || !prep.row) return
        setBusy(true)
        setError('')
        try { await repairClient.repair(prep.row) }
        catch (e) { setError(e?.safe ? e.message : 'Could not open repair session') }
        finally { setBusy(false) }
      }
    }, busy ? 'Opening repair session…' : (prep?.label || 'Repair in new session')),
    error ? h('div', { role: 'alert' }, error) : null,
    prep && !prep.enabled ? h('div', { className: 'hermes-fleet-note' }, prep.reason) : null
  )
}

export const CI_GROUPS = ['Macs', 'EC2 Linux', 'Metta', 'Ephemeral', 'Other']

// Same rule as fleet.category on the gateway; used when an older gateway sends no category.
export function ciCategory(m) {
  if (CI_GROUPS.includes(m.category)) return m.category
  const name = (m.name || '').toLowerCase()
  const labels = new Set((m.slots || []).flatMap((s) => s.labels || []).map((l) => l.toLowerCase()))
  if (m.ephemeral) return 'Ephemeral'
  if (name.startsWith('metta')) return 'Metta'
  if (labels.has('macos') || /(^|-)mac(-|$)/.test(name)) return 'Macs'
  if (name.startsWith('ec2-') || name.startsWith('hermes-hub') || labels.has('linux')) return 'EC2 Linux'
  return 'Other'
}

// CI machines -> one group per category with its capacity and health, in CI_GROUPS order.
export function groupCi(machines) {
  const by = new Map()
  for (const m of machines) {
    const k = ciCategory(m)
    if (!by.has(k)) by.set(k, [])
    by.get(k).push(m)
  }
  return CI_GROUPS.filter((k) => by.has(k)).map((name) => {
    const list = by.get(name), slots = list.flatMap((m) => m.slots)
    const busy = slots.filter((s) => s.state === 'busy').length
    const offline = slots.filter((s) => s.state === 'offline').length
    const warnings = list.reduce((n, m) => n + m.warnings.length, 0)
    const cpus = list.map((m) => m.load?.cpu_load1).filter((v) => typeof v === 'number')
    return {
      name, machines: list, busy, total: slots.length, offline, warnings,
      health: warnings ? 'bad' : offline ? 'warn' : 'good',
      load1Max: cpus.length ? Math.max(...cpus) : null
    }
  })
}


const CI_PROVIDERS = { blacksmith: 'Blacksmith', namespace: 'Namespace', 'hub-ci': 'hub CI VMs' }
export const CI_STALE_MS = 5 * 60000
// A runner last read longer ago than this is gone: never shown, counted, or allowed to age the chip.
export const CI_HISTORY_MAX_MS = 60 * 60000

// The backend supplies dimensions. Fallbacks keep older connected gateways usable during rollout.
function ciDimensions(m) {
  const labels = (m.slots || []).flatMap((s) => s.labels || [])
  const name = (m.name || '').toLowerCase()
  return {
    os: m.os || (m.category === 'Macs' || labels.some((l) => /macos|(^|-)mac(-|$)/i.test(l)) || ciCategory(m) === 'Macs' ? 'mac' : 'linux'),
    provider: m.provider === undefined ? (name.startsWith('blacksmith') ? 'blacksmith' : name.startsWith('nsc-') ? 'namespace' : m.ephemeral ? 'hub-ci' : null) : m.provider,
    size: m.size || null
  }
}

export function ciModel(ci, now = Date.now()) {
  const sections = ['mac', 'linux'].map((os) => ({ os, name: os === 'mac' ? 'Mac' : 'Linux', fixed: [], elastic: [], unobserved: 0, readinessWarnings: [] }))
  let hidden = 0, historical = false, dropped = 0
  const historicalTimes = []
  const displaySlot = (slot) => {
    // Source age applies to live slots too. A transport heartbeat or collector
    // tick cannot renew the GitHub observation behind them.
    if (slot.state !== 'unknown' || !['busy', 'idle', 'offline'].includes(slot.last_observed?.state)) {
      if (slot.last_observed) historicalTimes.push(Date.parse(slot.last_observed.observed_at))
      return slot
    }
    // A runner not read for longer than the bound is gone, not capacity: drop it from display and from
    // the staleness age, so one dead ephemeral runner cannot pin the chip stale or inflate its number.
    const seen = Date.parse(slot.last_observed.observed_at)
    if (Number.isFinite(seen) && now - seen > CI_HISTORY_MAX_MS) { dropped++; return { ...slot, state: 'dropped' } }
    historicalTimes.push(seen)
    historical = true
    return { ...slot, state: slot.last_observed.state, authoritativeSlot: slot }
  }
  for (const m of ci.machines || []) {
    const dim = ciDimensions(m), section = sections.find((s) => s.os === dim.os) || sections[1]
    section.readinessWarnings.push(...(m.warnings || []))
    if (dim.provider) {
      let pool = section.elastic.find((p) => p.id === dim.provider)
      if (!pool) section.elastic.push(pool = { id: dim.provider, name: CI_PROVIDERS[dim.provider] || dim.provider, busy: 0, sizes: {} })
      for (const raw of m.slots || []) {
        const slot = displaySlot(raw)
        if (!['busy', 'idle', 'offline'].includes(slot.state)) { if (slot.state !== 'dropped') section.unobserved++; continue }
        // Idle/offline, current or last observed, is finished history; only a slot never read is unobserved.
        if (slot.state !== 'busy') { hidden++; continue }
        pool.busy++
        if (dim.size) pool.sizes[dim.size] = (pool.sizes[dim.size] || 0) + 1
      }
    } else for (const raw of m.slots || []) {
      const slot = displaySlot(raw)
      if (!['busy', 'idle', 'offline'].includes(slot.state)) { if (slot.state !== 'dropped') section.unobserved++; continue }
      const warning = slot.warning ?? (m.warnings || []).some((w) => w.startsWith(`${slot.runner}:`))
      section.fixed.push({ ...slot, machine: m.name, labels: m.labels || slot.labels || [], warning })
    }
  }
  for (const s of sections) {
    s.fixed.sort((a, b) => Number(b.warning) - Number(a.warning) || ({ busy: 0, idle: 1, offline: 2 }[a.state] - { busy: 0, idle: 1, offline: 2 }[b.state]) || (a.runner || '').localeCompare(b.runner || ''))
    s.online = s.fixed.filter((r) => r.state !== 'offline')
    s.offline = s.fixed.filter((r) => r.state === 'offline')
    s.busy = s.fixed.filter((r) => r.state === 'busy').length
    const ready = s.online.filter((r) => !r.warning)
    s.full = ready.length > 0 && ready.every((r) => r.state === 'busy')
    s.elastic.sort((a, b) => Object.keys(CI_PROVIDERS).indexOf(a.id) - Object.keys(CI_PROVIDERS).indexOf(b.id))
    s.running = s.elastic.reduce((n, p) => n + p.busy, 0)
    s.warnings = s.fixed.filter((r) => r.warning)
    s.title = `${s.name}: ${[
      `${s.busy}/${s.online.length} self-hosted busy`,
      s.offline.length ? `${s.offline.length} offline` : null,
      s.warnings.length ? `${s.warnings.map((r) => r.runner).join(', ')}: readiness check failed` : null,
      ...s.readinessWarnings.filter((w) => !s.warnings.some((r) => w.startsWith(`${r.runner}:`))),
      ...s.elastic.filter((p) => p.busy).map((p) => `${p.name} ${p.busy} running`),
      s.unobserved ? `${s.unobserved} not observed` : null
    ].filter(Boolean).join(' · ')}`
  }
  const times = [Date.parse(ci.observed_at), ...historicalTimes]
  const at = times.every(Number.isFinite) ? Math.min(...times) : NaN
  const age = Number.isFinite(at) ? Math.max(0, now - at) : null
  const stale = historical || !['ready', 'not_configured'].includes(ci.state) || (age != null && age > CI_STALE_MS)
  // Data really old (or unknown): the chip says so and shows no number or pips, so nothing old reads as live.
  const expired = age == null || age > CI_HISTORY_MAX_MS
  const minutes = age == null ? null : Math.round(age / 60000)
  return { sections, stale, expired, dropped, minutes, age, hidden, total: sections.reduce((n, s) => n + s.busy + s.running, 0),
    tone: sections.some((s) => s.warnings.length || s.readinessWarnings.length) ? 'bad' : stale ? 'warn' : null,
    title: sections.map((s) => s.title).join('\n') + (stale ? `\nCI data ${minutes == null ? 'age unknown' : `${minutes} min old`}` : '')
      + (dropped ? `\n${dropped} runner${dropped === 1 ? '' : 's'} not seen for over ${CI_HISTORY_MAX_MS / 3600000} h hidden` : '') }
}

function CiPips({ section }) {
  return h('span', { className: 'hermes-ci-grid', 'aria-hidden': true }, ...section.fixed.map((r) => h('span', {
    key: r.id || r.runner, title: `${r.runner}: ${r.warning ? 'readiness check failed' : r.state}`,
    className: `hermes-ci-pip is-${r.warning ? 'warn' : r.state === 'busy' && section.full ? 'full' : r.state}${r.warning && r.state === 'busy' ? ' is-busy-warn' : ''}`
  })))
}

export function CiChip({ model }) {
  return h('span', { className: `hermes-ci-chip${model.stale ? ' is-stale' : ''}`, title: model.title },
    h('span', { className: 'hermes-ci-label' }, model.expired ? 'CI stale' : 'CI'),
    model.tone ? h('span', { className: `hermes-ci-dot is-${model.tone}`, 'data-ci-tone': model.tone }) : null,
    ...(model.expired ? [] : model.sections).flatMap((s, i) => [i ? h('span', { key: 'divider', className: 'hermes-ci-divider' }) : null,
      h('span', { key: s.os, className: 'hermes-ci-section', 'data-ci-os': s.os }, h(CiPips, { section: s }),
        s.running ? h('span', { className: 'hermes-ci-number' }, s.running) : null)]))
}

function CiFixedRow({ slot, section, repairClient, route, onOpen }) {
  const interactive = !!(repairClient && route)
  const title = `${slot.runner} · ${slot.warning ? 'readiness check failed' : SLOT_TITLE[slot.state]}\n${slot.labels.join(', ')}`
  return h('div', { className: 'hermes-ci-row', 'data-machine': slot.machine },
    h('span', { className: 'hermes-ci-name', title: slot.runner }, text(slot.runner)),
    h('span', { className: 'hermes-ci-row-detail' },
      h(interactive ? 'button' : 'span', { type: interactive ? 'button' : undefined, className: 'hermes-ci-slot-action',
        title, 'aria-label': title, 'data-runner-slot': slot.id,
        onClick: interactive ? () => onOpen(slot) : undefined, onMouseEnter: interactive ? () => onOpen(slot) : undefined
      }, h(CiPips, { section: { ...section, fixed: [slot] } })),
      h('span', { className: 'hermes-ci-labels', title: slot.labels.join(', ') }, slot.labels.join(', '))),
    h('span', { className: 'hermes-ci-count' }, `${slot.state === 'busy' ? 1 : 0}/1`))
}

function CiOfflineNote({ section, repairClient, route, onOpen }) {
  const interactive = !!(repairClient && route)
  return h('div', { className: 'hermes-ci-note' },
    section.offline.length ? `${section.offline.length} offline: ` : null,
    ...section.offline.flatMap((slot, i) => [i ? ', ' : null, h(interactive ? 'button' : 'span', {
      key: slot.id || slot.runner, className: 'hermes-ci-offline-name', type: interactive ? 'button' : undefined,
      title: `${slot.runner}: offline`, 'data-runner-slot': slot.id,
      onClick: interactive ? () => onOpen(slot) : undefined, onMouseEnter: interactive ? () => onOpen(slot) : undefined
    }, slot.runner)]),
    section.unobserved ? `${section.offline.length ? ' · ' : ''}${section.unobserved} not observed (no fresh reading)` : null)
}

export function CiPanel({ view, now = Date.now(), repairClient }) {
  const [openSlot, setOpenSlot] = useState(null)
  const model = ciModel(view.ci, now)
  const slotKey = (s) => s.id || s.runner
  const open = openSlot && model.sections.flatMap((s) => s.fixed).find((s) => slotKey(s) === openSlot)
  const onOpen = (slot) => setOpenSlot(slotKey(slot))
  return h('div', { className: 'hermes-ci-panel', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-ci-head' }, h('span', null, 'CI (GitHub Actions)'), h('span', null, `${model.total} running`)),
    h(SectionNote, { section: view.ci }),
    model.stale ? h('div', { className: 'hermes-ci-note', role: 'status' },
      `Last-observed CI display · ${model.minutes == null ? 'age unknown' : `${model.minutes} min old`}; not current capacity.`) : null,
    ...model.sections.map((s) => h('section', { key: s.os, 'data-ci-section': s.os },
      h('div', { className: 'hermes-ci-section-head' }, h('b', null, s.name), h(CiPips, { section: s }),
        h('span', null, `${s.busy}/${s.online.length} self-hosted busy${s.running ? ` · ${s.running} elastic running` : ''}`)),
      ...s.online.toSorted((a, b) => (a.runner || '').localeCompare(b.runner || '')).map((slot) => h(CiFixedRow, { key: slot.id || slot.runner, slot, section: s, repairClient, route: view.ci.route, onOpen })),
      ...s.elastic.map((p) => h('div', { key: p.id, className: 'hermes-ci-row', 'data-ci-provider': p.id },
        h('span', { className: 'hermes-ci-name' }, p.name, ' ', h('span', { className: 'hermes-ci-labels' }, 'elastic')),
        h('span', { className: 'hermes-ci-row-detail' },
          p.busy ? h('span', { className: 'hermes-ci-elastic-strip', 'aria-hidden': true }, ...Array.from({ length: p.busy }, (_, i) => h('i', { key: i }))) : null,
          h('span', { className: 'hermes-ci-labels' }, Object.entries(p.sizes).map(([size, count]) => `${count} × ${size}`).join(' · ') || (p.busy ? `${p.busy} running` : 'idle'))),
        h('span', { className: 'hermes-ci-count' }, p.busy))),
      h(CiOfflineNote, { section: s, repairClient, route: view.ci.route, onOpen }),
      s.readinessWarnings.length ? h('div', { className: 'hermes-ci-note' }, s.readinessWarnings.join(' · ')) : null)),
    open && repairClient && view.ci.route ? h('div', null,
      h('button', { type: 'button', onClick: () => setOpenSlot(null), 'aria-label': 'Close CI runner actions' }, 'Close actions'),
      h(SlotRepair, { key: slotKey(open), slot: open.authoritativeSlot || open, repairClient, route: view.ci.route, sourceError: view.ci.error })) : null,
    h('div', { className: 'hermes-ci-note' }, `${model.hidden} finished elastic registrations and ${view.ci.hidden_deregistered || 0} deregistered runners hidden`),
    h('div', { className: 'hermes-fleet-foot' }, `GitHub observations ${model.age == null ? 'age unknown' : ago(model.age)} · received ${ago(now - view.at)}`))
}

function SectionNote({ section }) {
  if (section.state === 'ready') return null
  const msg = {
    not_configured: 'Not configured on any connected gateway.',
    unknown: `Unknown: ${section.reason || 'no data yet'}`,
    unavailable: `Unavailable: ${section.reason || 'error'}`,
    stale: `Stale: ${section.reason || 'old data'}`
  }[section.state] || section.state
  return h('div', { className: 'hermes-fleet-note', role: 'status' }, msg)
}

// ── worker lifecycle timeline ────────────────────────────────────────────────────────────────────────────
// `gateways.events` (plugins/runners fleet.worker_events: the autoscaler's ledger, last 24 h, `at` in epoch
// seconds). One tick per event on a 24 h axis ending now. Absent (older gateway) or empty: nothing is drawn.
export const TIMELINE_WINDOW_MS = 24 * 3600 * 1000
export const TIMELINE_LANES = 4
// Closest two ticks of one lane may sit, as a share of the axis: ~5 px of the 680 px minimum panel.
export const TIMELINE_GAP = 0.008
export const EVENT_WORDS = { launched: 'launched', ready: 'ready for scheduling', draining: 'draining', removed: 'removed' }
const LANE_PX = 10

// Share of the axis (0 = window start, 1 = now), or null outside the window.
export function timelineX(atMs, now, windowMs = TIMELINE_WINDOW_MS) {
  const x = (atMs - (now - windowMs)) / windowMs
  return Number.isFinite(x) && x >= 0 && x <= 1 ? x : null
}

// Local wall-clock HH:MM.
export function clockTime(ms) {
  const d = new Date(ms)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

// "worker-3 · draining · consolidating spare capacity · 03:41"
export function eventTip(e) {
  return [text(e.worker), EVENT_WORDS[e.kind] || text(e.kind), text(e.reason).trim(), clockTime(e.at * 1000)].filter(Boolean).join(' · ')
}

// Events -> ticks `{key, worker, kind, at, x, pos, lane, tip}`, oldest first. `x` is the event's time on the
// axis; `pos` is where the tick is drawn. A worker keeps one lane for the whole window, so its life reads left
// to right. Workers are placed in order of their first event (then name), each in the lane where fewest of its
// ticks land within `gap` of a tick already there (lowest lane on a tie): workers acting at the same moment
// stack instead of covering each other. Ticks still closer than `gap` in one lane (one worker launched and
// ready within minutes, or more busy workers than lanes) are drawn `gap` apart, later ones moved right, so
// every tick keeps its own hover target. Same input, same output.
export function timelineTicks(events, now, { windowMs = TIMELINE_WINDOW_MS, lanes = TIMELINE_LANES, gap = TIMELINE_GAP } = {}) {
  if (!Array.isArray(events)) return []
  const ticks = []
  events.forEach((e, i) => {
    if (!e || typeof e.at !== 'number' || typeof e.worker !== 'string' || !e.worker.trim() || !(e.kind in EVENT_WORDS)) return
    const x = timelineX(e.at * 1000, now, windowMs)
    if (x == null) return
    ticks.push({ key: `${e.at}:${e.worker}:${e.kind}:${i}`, worker: e.worker, kind: e.kind, at: e.at, x, pos: x, lane: 0, tip: eventTip(e), i })
  })
  ticks.sort((a, b) => a.at - b.at || a.i - b.i)
  const byWorker = new Map()
  for (const t of ticks) byWorker.set(t.worker, [...(byWorker.get(t.worker) || []), t])
  const order = [...byWorker.keys()].sort((a, b) => byWorker.get(a)[0].at - byWorker.get(b)[0].at || (a < b ? -1 : a > b ? 1 : 0))
  const placed = Array.from({ length: Math.max(1, lanes) }, () => [])
  for (const worker of order) {
    const mine = byWorker.get(worker)
    const clashes = placed.map((xs) => mine.filter((t) => xs.some((x) => Math.abs(x - t.x) < gap)).length)
    const lane = clashes.indexOf(Math.min(...clashes))
    for (const t of mine) t.lane = lane
    placed[lane].push(...mine.map((t) => t.x))
  }
  for (let lane = 0; lane < placed.length; lane++) {
    const row = ticks.filter((t) => t.lane === lane)
    for (let i = 1; i < row.length; i++) row[i].pos = Math.max(row[i].x, row[i - 1].pos + gap)
    // Pushed past "now": pull the tail back from the right edge instead.
    if (row.length && row[row.length - 1].pos > 1) {
      row[row.length - 1].pos = 1
      for (let i = row.length - 2; i >= 0; i--) row[i].pos = Math.max(0, Math.min(row[i].pos, row[i + 1].pos - gap))
    }
  }
  return ticks.map(({ i, ...t }) => t)
}

// Hour labels at local round hours, every `stepHours`: [{x, label}].
export function timelineAxis(now, windowMs = TIMELINE_WINDOW_MS, stepHours = 6) {
  const start = now - windowMs, d = new Date(start), out = []
  d.setMinutes(0, 0, 0)
  if (d.getTime() < start) d.setHours(d.getHours() + 1)
  for (let guard = 0; d.getHours() % stepHours && guard < 24; guard++) d.setHours(d.getHours() + 1)
  for (let guard = 0; d.getTime() <= now && guard < 48; guard++, d.setHours(d.getHours() + stepHours))
    out.push({ x: timelineX(d.getTime(), now, windowMs), label: clockTime(d.getTime()) })
  return out.filter((a) => a.x != null)
}

const pct = (x) => `${(x * 100).toFixed(3)}%`

export function Timeline({ events, now }) {
  const ticks = timelineTicks(events, now)
  if (!ticks.length) return null
  const lanes = Math.max(...ticks.map((t) => t.lane)) + 1
  const axis = timelineAxis(now)
  return h('div', {
    className: 'hermes-fleet-timeline', 'data-timeline': ticks.length, role: 'group',
    'aria-label': `Worker lifecycle, last 24 hours: ${ticks.length} event${ticks.length === 1 ? '' : 's'}`
  },
    h('div', { className: 'hermes-fleet-tl-track', 'data-lanes': lanes, style: { height: `${lanes * LANE_PX}px` } },
      ...axis.map((a) => h('i', { key: `g${a.x}`, className: 'hermes-fleet-tl-grid', 'aria-hidden': 'true', style: { left: pct(a.x) } })),
      ...ticks.map((t) => h('span', {
        key: t.key, className: `hermes-fleet-tl-tick is-${t.kind}`, role: 'img', title: t.tip, 'aria-label': t.tip,
        'data-kind': t.kind, 'data-worker': t.worker, 'data-lane': t.lane,
        style: { left: pct(t.pos), top: `${t.lane * LANE_PX + 1}px` }
      }))),
    // The label slides from left-aligned at the window start to right-aligned at now, so none is cut off.
    h('div', { className: 'hermes-fleet-tl-axis', 'aria-hidden': 'true' },
      ...axis.map((a) => h('span', { key: `l${a.x}`, style: { left: pct(a.x), transform: `translateX(-${pct(a.x)})` } }, a.label))),
    h('div', { className: 'hermes-fleet-tl-legend', 'data-legend': 'worker-events' },
      ...Object.keys(EVENT_WORDS).map((k) => h('span', { key: k, 'data-kind': k },
        h('i', { className: `hermes-fleet-tl-key is-${k}`, 'aria-hidden': 'true' }), EVENT_WORDS[k]))))
}

// Machines that were shut down on purpose get one line under the grid, not a row each: a row of
// dotted slots and hours-old CPU/RAM numbers for a machine that is off reads as "still there".
function StoppedNote({ machines, now, hiddenProbes = 0, hiddenStopped = 0 }) {
  if (!machines.length && !hiddenProbes && !hiddenStopped) return null
  return h('div', { className: 'hermes-fleet-note hermes-fleet-stopped', 'data-stopped': machines.length },
    hiddenProbes || hiddenStopped ? `${hiddenProbes} probes and ${hiddenStopped} long-stopped machines hidden. ` : null,
    machines.length ? `${machines.length} off: ` : '',
    ...machines.flatMap((m, i) => [i ? ', ' : null, h('span', {
      key: m.name, 'data-machine': m.name,
      title: `stopped: ${m.hold_reason ? text(m.hold_reason) : 'no reason recorded'} (held by ${m.hold_owner ? text(m.hold_owner) : m.hold_by ? text(m.hold_by) : 'unknown'}, ${typeof m.hold_at === 'number' ? ago(now - m.hold_at) : 'time unknown'}); machine is off (${text(m.reason)})`
    }, text(m.name))]))
}

export const RUNNERS_VERSION = '1.1.0'
export const SCALER_COMMIT_MS = 200
export const SCALER_READ_TIMEOUT_MS = REQUEST_TIMEOUT_MS
export const SCALER_PEER_WAIT_MS = 1500
export const SCALER_MAX_WORKERS = 10
const SCALER_PATH = '/v1/scaler/limits'

function validLimits(body) {
  if (body?.contract_version !== 1 || body.ok !== true ||
      !['min', 'max', 'active', 'asg_max'].every((k) => Number.isInteger(body[k]) && body[k] >= 0 && body[k] <= SCALER_MAX_WORKERS) ||
      body.min > body.max) throw Error('Invalid scaler response')
  return body
}

// Discover once per connection (limits are machine-wide), then pin every write to the answering route.
// Never retry a POST on another host: a failed response may still have applied the change.
// Bound GET reads client-side and back off failing peer routes so a wedged non-scaler gateway (e.g.
// local) never hides the hub's worker/slot sliders behind a 20-60s IPC deadline.
export function createScalerClient(ctx, hostRef = host, path = SCALER_PATH, validate = validLimits, options = {}) {
  const {
    readTimeoutMs = SCALER_READ_TIMEOUT_MS,
    writeTimeoutMs = 60000,
    peerWaitMs = SCALER_PEER_WAIT_MS,
    clock = () => Date.now()
  } = options
  const backoff = new Map()
  const recordFailure = (connectionId, error) => {
    const failures = (backoff.get(connectionId)?.failures || 0) + 1
    backoff.set(connectionId, {
      failures,
      lastError: error,
      nextAt: clock() + Math.min(POLL_OPEN_MS * 2 ** (failures - 1), BACKOFF_MAX_MS)
    })
  }
  const request = async (route, opts = {}) => validate(await ctx.rest(
    `${path}?profile=${encodeURIComponent(route.targetProfile)}`,
    { connectionId: route.connectionId, timeoutMs: writeTimeoutMs, ...opts }))
  return {
    async read() {
      const routes = new Map()
      for (const route of (await hostRef.profileRoutes()).filter(validRoute)) {
        const prev = routes.get(route.connectionId)
        if (!prev || route.targetProfile === 'default') routes.set(route.connectionId, route)
      }
      const allRoutes = [...routes.values()]
      const now = clock()
      const eligible = allRoutes.filter((r) => (backoff.get(r.connectionId)?.nextAt || 0) <= now)
      const skipped = eligible.length ? allRoutes.filter((r) => (backoff.get(r.connectionId)?.nextAt || 0) > now) : []
      const targets = eligible.length ? eligible : allRoutes
      let peerTimer = null
      const peerWaiters = new Set()
      const armPeerDeadline = () => {
        if (peerTimer !== null || !peerWaiters.size) return
        peerTimer = setTimeout(() => {
          peerTimer = null
          for (const abort of [...peerWaiters]) abort()
        }, peerWaitMs)
      }
      let results
      try {
        results = await Promise.all(targets.map((route) => new Promise((resolve) => {
          let done = false
          const finish = (outcome) => {
            if (done) return
            done = true
            clearTimeout(readTimer)
            peerWaiters.delete(onTimeout)
            resolve(outcome)
          }
          const onTimeout = () => {
            const err = Error(`Scaler read timed out for ${route.connectionId}`)
            recordFailure(route.connectionId, err)
            finish({ error: err })
          }
          const readTimer = setTimeout(onTimeout, readTimeoutMs)
          peerWaiters.add(onTimeout)
          request(route, { timeoutMs: readTimeoutMs }).then(
            (limits) => {
              if (done) return
              backoff.delete(route.connectionId)
              finish({ route, limits })
              armPeerDeadline()
            },
            (e) => {
              if (done) return
              // Desktop's expected-404 bridge preserves only the message, not status.
              if ((e?.status ?? e?.statusCode) === 404 || /^404:/.test(e?.message || '')) {
                backoff.delete(route.connectionId)
                finish(null)
              } else {
                recordFailure(route.connectionId, e)
                finish({ error: e })
              }
            }
          )
        })))
      } finally {
        clearTimeout(peerTimer)
      }
      const supported = results.filter((r) => r?.limits)
      if (supported.length > 1) throw Error('Multiple autoscalers connected; limits not changed')
      if (!supported.length) {
        const err = results.find((r) => r?.error)?.error || skipped.map((r) => backoff.get(r.connectionId)?.lastError).find(Boolean)
        if (err) throw err
      }
      return supported[0] || null
    },
    async write(source, limits) {
      return { route: source.route, limits: await request(source.route, { method: 'POST', body: limits }) }
    }
  }
}

const validCap = n => Number.isInteger(n) && n >= 1 && n <= 32
function validCaps(body) {
  if (body?.contract_version !== 1 || body.ok !== true || !validCap(body.default) ||
      !Array.isArray(body.slots) || !body.slots.every(row => /^worker-a[1-9][0-9]*$/.test(row.slot) &&
        validCap(row.cap) && typeof row.override === 'boolean' &&
        ['delivered', 'pending', 'failed', 'not_live'].includes(row.delivery) &&
        (row.adopted === null || typeof row.adopted === 'boolean') &&
        (row.error === null || typeof row.error === 'string')) ||
      new Set(body.slots.map(row => row.slot)).size !== body.slots.length)
    throw Error('Invalid scaler response')
  return body
}
const CAPS_TIMEOUT_MS = 20000
// Both methods return confirmed saved desire. Delivery/adoption are independent per-slot observations.
export function createCapsClient(ctx, hostRef = host, options = {}) {
  return createScalerClient(ctx, hostRef, '/v1/scaler/caps', validCaps, { writeTimeoutMs: CAPS_TIMEOUT_MS, ...options })
}

// One normal fleet-cadence poll. Starts allocate order; only accepted completions supersede reads.
// Draft/write revisions and client-generation/unmount are hard fences; never retry a POST.
function useCaps(client) {
  const [source, setSource] = useState(null), [draft, setDraft] = useState(null)
  const [error, setError] = useState(null), [saving, setSaving] = useState(false), [saved, setSaved] = useState(false)
  const current = useRef(null), pending = useRef(null), busy = useRef(0)
  const timer = useRef(null), savedTimer = useRef(null), generation = useRef(0), revision = useRef(0)
  const readSequence = useRef(0), acceptedRead = useRef(0)
  const acceptRead = (epoch, rev, read) => {
    if (epoch !== generation.current || rev !== revision.current || read <= acceptedRead.current) return false
    acceptedRead.current = read
    return true
  }
  useEffect(() => {
    const epoch = ++generation.current
    current.current = null; pending.current = null; busy.current = 0
    setSource(null); setDraft(null); setSaving(false); setSaved(false); setError(null)
    const load = async () => {
      if (!client || busy.current || pending.current || document.visibilityState === 'hidden') return
      const read = ++readSequence.current, rev = revision.current
      try {
        const next = await client.read()
        if (acceptRead(epoch, rev, read)) {
          current.current = next; setSource(next); setError(null)
        }
      } catch (e) {
        if (acceptRead(epoch, rev, read)) {
          current.current = null; setSource(null); setError(text(e?.message || e))
        }
      }
    }
    load()
    const poll = setInterval(load, POLL_OPEN_MS)
    return () => { generation.current++; clearInterval(poll); clearTimeout(timer.current); clearTimeout(savedTimer.current) }
  }, [client])
  const save = async payload => {
    if (!current.current) return
    clearTimeout(timer.current); clearTimeout(savedTimer.current); pending.current = null
    const owner = current.current, epoch = generation.current, rev = ++revision.current
    const alive = () => epoch === generation.current
    busy.current++; setSaving(true); setSaved(false); setError(null)
    try {
      const receipt = await client.write(owner, payload)
      if (!alive() || rev !== revision.current) return
      // A slot POST returns just that slot. Preserve the other rows until the normal full status poll.
      const rows = new Map((current.current || owner).limits.slots.map(row => [row.slot, row]))
      for (const row of receipt.limits.slots) rows.set(row.slot, row)
      const next = { ...receipt, limits: { ...receipt.limits, slots: [...rows.values()] } }
      current.current = next; setSource(next); setSaved(true)
      savedTimer.current = setTimeout(() => { if (alive()) setSaved(false) }, 2000)
    } catch (e) {
      if (alive() && rev === revision.current) setError(`Slots not saved: ${text(e?.message || e)}. No automatic retry.`)
    } finally {
      if (alive()) {
        busy.current--; setSaving(busy.current > 0)
        if (rev === revision.current) setDraft(null)
      }
    }
  }
  const change = value => {
    if (!current.current || !validCap(Number(value))) return
    clearTimeout(timer.current); revision.current++
    pending.current = Number(value); setDraft(Number(value))
  }
  const commit = () => {
    clearTimeout(timer.current)
    if (pending.current === null) return
    timer.current = setTimeout(() => {
      const value = pending.current
      if (value === current.current?.limits.default) { pending.current = null; setDraft(null); return }
      if (validCap(value)) void save({ all: value })
    }, SCALER_COMMIT_MS)
  }
  return { source, draft, error, saving, saved, save, change, commit }
}

function CapsControls({ caps }) {
  if (!caps.source && !caps.error) return null
  return h('div', { className: 'hermes-fleet-scaler' },
    caps.source ? h('label', { title: 'Default for all managed workers; explicit per-worker overrides are preserved' },
      'Slots per worker ', h('input', { type: 'range', min: 1, max: 32, step: 1,
        'aria-label': 'Slots per worker',
        value: caps.draft ?? caps.source.limits.default,
        onChange: e => caps.change(e.target.value), onPointerUp: caps.commit, onKeyUp: caps.commit, onBlur: caps.commit }),
      h('output', null, String(caps.draft ?? caps.source.limits.default))) : null,
    caps.saving || caps.saved ? h('span', { role: 'status' }, caps.saving ? 'Saving…' : 'Saved') : null,
    caps.error ? h('span', { role: 'alert' }, caps.error) : null)
}

function CapEditor({ m, caps, row }) {
  const [open, setOpen] = useState(false), [value, setValue] = useState(String(row.cap))
  const pending = row.adopted !== true
  const delivery = row.delivery === 'failed' ? `delivery failed: ${text(row.error || 'unknown error')}`
    : row.delivery === 'delivered' ? 'delivered, waiting for the worker'
    : row.delivery === 'not_live' ? 'worker not live' : 'delivery pending'
  const title = `${caps.source.limits.default} default · ${row.cap} for this worker` +
    (pending ? ` · Saved ${row.cap} · worker adopts it when it can (${delivery})` : '')
  return h('span', { className: 'hermes-fleet-cap' },
    h('button', { type: 'button', 'aria-label': `Edit slots for ${m.name}`, title, 'data-tip': title,
      onClick: () => { setValue(String(row.cap)); setOpen(!open) } },
      `${m.slots == null ? m.running.length : `${m.running.length}/${m.slots}`}${row.override ? ' ·' : ''}`,
      pending ? h('span', { 'data-cap-pending': true, 'aria-label': 'Saved, pending worker adoption',
        style: { opacity: .6, marginLeft: '3px' } }, '◌') : null),
    open ? h('span', { className: 'hermes-fleet-cap-editor', role: 'group', 'aria-label': `Edit ${m.name}` },
      h('input', { type: 'number', min: 1, max: 32, step: 1, value,
        'aria-label': `Slots for ${m.name}`, onChange: e => setValue(e.target.value) }),
      h('button', { type: 'button', 'data-action': 'save-cap', disabled: !/^\d+$/.test(value) || !validCap(Number(value)),
        onClick: () => { setOpen(false); void caps.save({ slot: m.name, cap: Number(value) }) } }, 'Save'),
      h('button', { type: 'button', 'data-action': 'reset-cap',
        onClick: () => { setOpen(false); void caps.save({ slot: m.name, clear: true }) } }, 'Reset to default'),
      h('button', { type: 'button', onClick: () => setOpen(false) }, 'Cancel')) : null)
}

export function ScalerControls({ client }) {
  const [source, setSource] = useState(null)
  const [draft, setDraft] = useState(null)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const current = useRef(null), pending = useRef(null), busy = useRef(false)
  const timer = useRef(null), revision = useRef(0), generation = useRef(0)
  useEffect(() => {
    generation.current++
    busy.current = false; pending.current = null; current.current = null
    setSaving(false); setDraft(null); setSource(null); setError(null)
    let disposed = false, readSequence = 0, acceptedRead = 0
    const acceptRead = (rev, read) => {
      if (disposed || rev !== revision.current || read <= acceptedRead) return false
      acceptedRead = read
      return true
    }
    const load = async () => {
      if (busy.current || pending.current || document.visibilityState === 'hidden') return
      const rev = revision.current, read = ++readSequence
      try {
        const next = await client.read()
        if (acceptRead(rev, read)) { current.current = next; setSource(next); setError(null) }
      } catch (e) {
        if (acceptRead(rev, read)) { setError(text(e?.message || e)); current.current = null; setSource(null) }
      }
    }
    load()
    const poll = setInterval(load, POLL_OPEN_MS)
    return () => { disposed = true; generation.current++; clearInterval(poll); clearTimeout(timer.current) }
  }, [client])
  const change = (key, value) => {
    if (busy.current || !current.current) return
    clearTimeout(timer.current)
    revision.current++
    const next = { ...(pending.current || current.current.limits), [key]: Number(value) }
    if (key === 'min') next.max = Math.max(next.min, next.max)
    else next.min = Math.min(next.min, next.max)
    pending.current = { min: next.min, max: next.max }
    setDraft(pending.current)
  }
  const commit = () => {
    clearTimeout(timer.current)
    if (busy.current || !pending.current || !current.current) return
    const epoch = generation.current
    const isCurrent = () => epoch === generation.current
    timer.current = setTimeout(async () => {
      const next = pending.current, owner = current.current
      if (!next || !owner || !isCurrent()) return
      if (next.min === owner.limits.min && next.max === owner.limits.max) {
        pending.current = null; setDraft(null); return
      }
      busy.current = true; setSaving(true); setError(null)
      revision.current++
      try {
        const readback = await client.write(owner, next)
        if (isCurrent()) { current.current = readback; setSource(readback) }
      } catch (e) {
        if (isCurrent()) {
          current.current = null; setSource(null)
          setError(`Limits not confirmed: ${text(e?.message || e)}. Refresh before retrying.`)
        }
      } finally {
        if (isCurrent()) {
          busy.current = false; pending.current = null
          setSaving(false); setDraft(null)
        }
      }
    }, SCALER_COMMIT_MS)
  }
  if (!source && !error) return null // older/non-scaler gateways: unsupported, not a broken slider
  const limits = draft || source?.limits
  return h('div', { className: 'hermes-fleet-scaler', 'data-slot': 'runners-scaler' },
    limits ? ['min', 'max'].map((key) => h('label', { key },
      `${key === 'min' ? 'Min' : 'Max'} workers `,
      h('input', { type: 'range', min: 0, max: SCALER_MAX_WORKERS, step: 1, value: limits[key],
        'aria-label': `${key === 'min' ? 'Min' : 'Max'} workers`, disabled: saving,
        onChange: (e) => change(key, e.target.value), onPointerUp: commit, onKeyUp: commit, onBlur: commit }),
      h('output', null, String(limits[key])))) : null,
    source ? h('span', { role: 'status' }, `ACTIVE ${source.limits.active}${saving ? ' · Saving…' : ''}`) : null,
    error ? h('span', { role: 'alert', className: 'hermes-fleet-warning' }, error) : null)
}

export function Panel({ view, now, repairClient, throttle = null, onThrottle, throttleError, scalerClient, capsClient, refreshing = false, onRefresh = null }) {
  const caps = useCaps(capsClient)
  const snapshotNow = gatewaySnapshotNow(view, now)
  const s = summarize(view, throttle, now)
  const stopped = view.gateways.machines.filter((m) => m.state === 'stopped')
  const updatedAt = typeof view.gateways?.at === 'number' && Number.isFinite(view.gateways.at) ? view.gateways.at : view.at
  const snapshotAgeMs = typeof updatedAt === 'number' && Number.isFinite(updatedAt) ? Math.max(0, now - updatedAt) : 0
  const snapshotStale = view.gateways.state === 'stale' || snapshotAgeMs > SNAPSHOT_STALE_MS
  const staleAgeText = ago(snapshotAgeMs).replace(/ ago$/, '')
  return h('div', { className: 'hermes-fleet', 'data-runners-version': RUNNERS_VERSION, 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-fleet-head' },
      h('span', null, 'Gateway workers',
        refreshing ? h('span', { className: 'hermes-fleet-refreshing', 'data-slot': 'runners-refreshing' }, ' · Refreshing…') : null),
      h('span', null, `${s.gBusy} / ${s.gSlots} slots busy`,
        s.gWaiting != null ? h('span', { title: 'Unleased ready cards assigned to gateway-dispatched profiles, counted once across board replicas. Excludes non-dispatched assignees; some cards cannot run on every machine.' }, ` · ${s.gWaiting} waiting`) : null)),
    snapshotStale
      ? h('div', { className: 'hermes-fleet-stale-banner', role: 'status', 'data-slot': 'runners-stale-banner' },
          h('span', null, `Cached snapshot (${staleAgeText === 'just now' ? 'stale' : `${staleAgeText} old`})${view.gateways.reason ? ` · ${text(view.gateways.reason)}` : ' · not live'}`),
          onRefresh ? h('button', {
            type: 'button',
            className: 'hermes-fleet-retry',
            disabled: refreshing,
            onClick: onRefresh
          }, refreshing ? 'Refreshing…' : 'Retry') : null)
      : h(SectionNote, { section: view.gateways }),
    h(ThrottleBar, { throttle, onThrottle, error: throttleError }),
    h('div', { className: 'hermes-fleet-scaler-group' },
      scalerClient ? h(ScalerControls, { client: scalerClient }) : null,
      h(CapsControls, { caps })),
    h('div', { className: `hermes-fleet-gw${snapshotStale ? ' is-snapshot-stale' : ''}` },
      h(GatewayHead),
      ...view.gateways.machines.filter((m) => m.state !== 'stopped').map((m) => h(GatewayRow, { key: m.name, m, now, snapshotNow, limit: limitRow(throttle, m.name), caps }))),
    h(Timeline, { events: view.gateways.events, now }),
    h(StoppedNote, { machines: stopped, now, hiddenProbes: view.gateways.hidden_probes, hiddenStopped: view.gateways.hidden_stopped }),
    h('div', { className: 'hermes-fleet-foot' }, `Updated ${ago(now - updatedAt)} · every ${POLL_OPEN_MS / 1000}s`)
  )
}

function useVisible() {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  return visible
}

function useNow(active) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 5000)
    return () => clearInterval(t)
  }, [active])
  return now
}

// Track = capacity, fill = scheduled. Green while there is room, red once every slot is taken.
export function meterTone(m) {
  if (!m.slots) return 'none'
  return m.busy >= Math.min(m.slots, m.usable ?? m.slots) ? 'full' : 'ok'
}

// Pure status-chip model; the panel keeps its existing slot rendering.
export function pipGroups(view, throttle = null, now = Date.now()) {
  const totals = summarize(view, throttle, now)
  const troubleNow = gatewaySnapshotNow(view, now)
  const typical = Number.isFinite(view.gateways.launch_ready_s) && view.gateways.launch_ready_s > 0
    ? view.gateways.launch_ready_s : 34 * 60
  return (view.gateways.machines || [])
    .filter((m) => m.state !== 'stopped' && Number.isInteger(m.slots) && m.slots > 0)
    .sort((a, b) => Number(isHub(b)) - Number(isHub(a)) || a.name.localeCompare(b.name))
    .map((m) => {
      const hub = isHub(m), busy = m.running.length, launching = isLaunching(m)
      const limit = slotLimit(m, limitRow(throttle, m.name))
      const throttled = limit?.throttled || 0
      const launchEvent = (view.gateways.events || []).filter((e) => e.worker === m.name && e.kind === 'launched').sort((a, b) => b.at - a.at)[0]
      const age = Math.max(0, now / 1000 - (m.launched_at ?? launchEvent?.at ?? now / 1000))
      const lit = Math.round(Math.min(1, age / typical) * m.slots)
      const full = meterTone(hub ? totals.hub : totals.workers) === 'full'
      const trouble = workerTroubleSummary(m, troubleNow)
      const pips = Array.from({ length: m.slots }, (_, i) => {
        if (launching) return i < lit ? 'booted' : 'boot'
        if (i < busy) return m.state === 'draining' ? 'drain' : m.state === 'lost' || full ? 'lost' : 'busy'
        if (m.state === 'draining') return 'gone'
        return i >= m.slots - throttled ? 'thr' : 'free'
      })
      const baseTitle = launching
        ? `${m.name}: launching, ${Math.floor(age / 60)} min in (ready in ~${Math.max(0, Math.round((typical - age) / 60))})`
        : m.state === 'draining' ? `${m.name}: draining, ${busy} card${busy === 1 ? '' : 's'} finishing`
          : m.state === 'lost' ? `${m.name}: lost, holding ${busy} cards`
            : `${m.name}: ${busy}/${m.slots} busy${throttled ? `, ${throttled} throttled` : ''}`
      const title = trouble ? `${baseTitle} · ${trouble.badge} (${trouble.tooltip})` : baseTitle
      return {
        name: m.name, hub, state: launching ? 'launching' : m.state, lost: m.state === 'lost',
        trouble: trouble?.severity || null, troubleText: trouble?.tooltip || null,
        pips, title
      }
    })
}

export function PipChip({ groups }) {
  return h('span', { className: 'hermes-fleet-chipgroups', 'aria-hidden': true },
    ...[true, false].map((hub) => h('span', { key: String(hub), className: 'hermes-fleet-chippool' },
      ...groups.filter((g) => g.hub === hub).map((g) => h('span', {
        key: g.name, 'data-pip-machine': g.name, 'data-pip-trouble': g.trouble || undefined, title: g.title,
        className: `hermes-fleet-chipgroup${g.hub ? ' is-hub' : ''}${g.lost ? ' is-lost' : ''}${g.trouble ? ` is-trouble-${g.trouble}` : ''}${g.state === 'launching' ? ' is-launching' : ''}`
      }, ...g.pips.map((state, i) => h('span', { key: i, className: `hermes-fleet-pip is-${state}` })))))))
}

// The React Query cache keeps the last view across refetches (no flicker, no spinner);
// one poll runs at a time and polling stops while the window is hidden.
// The gateway stream (ctx.onEvent; older hosts: host.onEvent). Returns a disposer, or null without one.
export function onPush(ctx, type, fn) {
  const subscribe = typeof ctx?.onEvent === 'function' ? ctx.onEvent : typeof host?.onEvent === 'function' ? host.onEvent : null
  return subscribe ? subscribe(type, fn) : null
}

export function Runners({ ctx }) {
  const [open, setOpen] = useState(false)
  const visible = useVisible()
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const client = useQueryClient()
  const throttleLive = useRef(-Infinity)
  const forceNext = useRef(false)
  const wasVisible = useRef(visible)
  const mounted = useRef(true)
  const refreshSeq = useRef(0)
  const [refreshing, setRefreshing] = useState(false)
  const repairClient = useMemo(() => createRepairClient(ctx), [ctx])
  const scalerClient = useMemo(() => createScalerClient(ctx), [ctx])
  const capsClient = useMemo(() => createCapsClient(ctx), [ctx])
  const query = useQuery({
    queryKey: ['runners', 'fleet'],
    queryFn: () => {
      const force = forceNext.current
      forceNext.current = false
      return transport.poll({ force })
    },
    refetchInterval: visible ? (open ? POLL_OPEN_MS : POLL_CLOSED_MS) : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  const triggerRefresh = () => {
    const seq = ++refreshSeq.current
    forceNext.current = true
    setRefreshing(true)
    Promise.resolve(query.refetch()).finally(() => {
      if (mounted.current && refreshSeq.current === seq) setRefreshing(false)
    })
  }
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('hermes-show-runners', show)
    return () => window.removeEventListener('hermes-show-runners', show)
  }, [])
  useEffect(() => {
    if (open && visible) triggerRefresh()
  }, [open])
  useEffect(() => {
    const resumed = !wasVisible.current && visible
    wasVisible.current = visible
    if (resumed) triggerRefresh()
  }, [visible])
  useEffect(() => {
    const offFleet = onPush(ctx, FLEET_EVENT, (ev) => {
      if (transport.applyPush(ev?.payload)) client.setQueryData(['runners', 'fleet'], transport.view())
    })
    const offThrottle = onPush(ctx, SNAPSHOT_EVENT, (ev) => {
      const p = ev?.payload
      const cur = client.getQueryData(['runners', 'throttle'])
      if (!p?.feed || !cur || cur.feed !== p.feed || !p.throttle || typeof p.throttle.percent !== 'number') return
      throttleLive.current = Date.now()
      client.setQueryData(['runners', 'throttle'], p.throttle)
    })
    return () => { offFleet?.(); offThrottle?.() }
  }, [ctx, transport, client])
  const now = useNow(visible)
  const view = query.data
  // The token throttle and per-gateway slot limits (throughput plugin). Absent or failing: nothing is crossed out.
  const [throttleError, setThrottleError] = useState(null)
  const tq = useQuery({
    queryKey: ['runners', 'throttle'],
    queryFn: async () => { try { return await bridge(THROTTLE_PATH) } catch { return null } },
    // Pushed once a minute while the gateway sees our reads: then only the safety read (which also renews interest).
    refetchInterval: visible ? (now - throttleLive.current < PUSH_TRUST_MS ? SAFETY_MS : POLL_OPEN_MS) : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  const throttle = tq.data && typeof tq.data === 'object' && 'percent' in tq.data ? tq.data : null
  const onThrottle = async (capPerMin) => {
    try {
      await bridge(THROTTLE_PATH, { method: 'PUT', body: { cap_per_min: capPerMin } })
      setThrottleError(null)
    } catch (e) {
      setThrottleError(`throttle not set: ${e?.message || e}`)
    }
    tq.refetch()
  }
  const s = view ? summarize(view, throttle, now) : null
  const groups = view ? pipGroups(view, throttle, now) : []
  const launching = groups.filter((g) => g.state === 'launching').map((g) => `${g.name} launching`)
  const label = s
    ? `hub ${s.hub.busy}/${s.hub.slots} · workers ${s.workers.busy}/${s.workers.slots}${launching.length ? ` · ${launching.join(' · ')}` : ''}`
    : 'Runners …'
  const title = s ? groups.map((g) => g.title).join(' · ') : 'Loading runners'
  return h(Popover, { open, onOpenChange: setOpen },
    h(PopoverTrigger, { asChild: true },
      h('button', { type: 'button', className: BAR, 'data-slot': 'runners-chip', 'aria-label': `Show runners: ${label}`, title },
        s && (s.tone === 'bad' || s.tone === 'warn') ? h(StatusDot, { tone: s.tone }) : null,
        s ? (groups.length ? h(PipChip, { groups }) : h('span', null, 'Workers 0'))
          : h('span', null, label))),
    h(PopoverContent, {
      side: 'top', align: 'end', sticky: 'always', 'aria-label': 'Runners',
      className: 'hermes-fleet-popover',
      'data-selectable-text': 'true',
      style: { width: 'max-content', minWidth: 'min(680px, calc(100vw - 24px))', maxWidth: 'calc(100vw - 24px)', maxHeight: '70vh', overflowY: 'auto', overflowX: 'auto', scrollbarGutter: 'stable', userSelect: 'text', WebkitUserSelect: 'text' }
    }, h(GrafanaLink), view ? h(Panel, { view, now, repairClient, scalerClient, capsClient, refreshing, onRefresh: triggerRefresh }) : h('div', { className: 'hermes-fleet-note' }, query.error ? `Unavailable: ${text(query.error.message)}` : 'Loading…'))
  )
}

export function CI({ ctx }) {
  const [open, setOpen] = useState(false)
  const visible = useVisible()
  const now = useNow(visible)
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const repairClient = useMemo(() => createRepairClient(ctx), [ctx])
  // Runners owns the shared cache's polling interval. CI observes it and refreshes on open,
  // rather than adding a second observer timer (deduplication only covers in-flight reads).
  const query = useQuery({ queryKey: ['runners', 'fleet'], queryFn: () => transport.poll(),
    refetchInterval: false, refetchIntervalInBackground: false,
    refetchOnWindowFocus: false, retry: false, staleTime: 5000 })
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('hermes-show-ci', show)
    return () => window.removeEventListener('hermes-show-ci', show)
  }, [])
  useEffect(() => { if (open && visible) query.refetch() }, [open])
  const view = query.data
  const model = ciModel(view?.ci || { state: 'unknown', machines: [] }, now)
  return h(Popover, { open, onOpenChange: setOpen },
    h(PopoverTrigger, { asChild: true }, h('button', { type: 'button', className: BAR,
      'data-slot': 'ci-chip', 'aria-label': `Show CI: ${model.title}`, title: model.title }, h(CiChip, { model }))),
    h(PopoverContent, { side: 'top', align: 'end', sticky: 'always', 'aria-label': 'CI (GitHub Actions)',
      'data-selectable-text': 'true',
      className: 'hermes-ci-popover', style: { width: '620px', maxWidth: 'calc(100vw - 24px)', maxHeight: '70vh', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' } },
    view ? h(CiPanel, { view, now, repairClient }) : h('div', { className: 'hermes-fleet-note' }, query.error ? `Unavailable: ${text(query.error.message)}` : 'Loading…')))
}

export const CSS = `
.hermes-fleet-scaler-group{display:flex;gap:16px;flex-wrap:wrap}
.hermes-fleet-cap{position:relative}
.hermes-fleet-cap>button{background:none;border:0;color:inherit;cursor:pointer;font:inherit;padding:0}
.hermes-fleet-cap>button:hover::after,.hermes-fleet-cap>button:focus-visible::after{content:attr(data-tip);position:absolute;right:0;bottom:100%;padding:5px 8px;background:var(--ui-bg-primary,#222);border:1px solid var(--ui-border,#555);border-radius:4px;white-space:nowrap;z-index:11;font-size:11px}
.hermes-fleet-cap-editor{position:absolute;right:0;top:100%;z-index:10;display:flex;gap:6px;padding:8px;background:var(--ui-bg-primary,#222);border:1px solid var(--ui-border,#555);border-radius:6px;white-space:nowrap}
.hermes-fleet-cap-editor input{width:52px}
.hermes-fleet-scaler{display:flex;align-items:center;gap:16px;flex-wrap:wrap;font-size:11px;color:var(--ui-text-secondary);margin:6px 0 10px}
.hermes-fleet-scaler label{display:flex;align-items:center;gap:6px;white-space:nowrap}
.hermes-fleet-scaler input{width:110px;accent-color:var(--ui-text-secondary)}
.hermes-fleet-scaler output{min-width:1ch;font-variant-numeric:tabular-nums}
.hermes-ci-chip{display:inline-flex;align-items:center;gap:6px;color:var(--ui-text-tertiary,#8b8b94);font-size:10px;line-height:1;white-space:nowrap}
.hermes-ci-chip.is-stale{opacity:.45}
.hermes-ci-label{font-size:10px;font-weight:600;color:#a9a9b2;letter-spacing:.03em;margin-right:1px}
.hermes-ci-dot{width:6px;height:6px;border-radius:50%;background:#d08a1e}
.hermes-ci-dot.is-bad{background:#d64545}
.hermes-ci-section{display:inline-flex;align-items:center;gap:3px}
.hermes-ci-grid{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(2,4px);grid-auto-columns:4px;gap:1px;flex:none}
.hermes-ci-pip{width:4px;height:4px;border-radius:50%;background:rgba(255,255,255,.14)}
.hermes-ci-pip.is-busy{background:#2ea043}
.hermes-ci-pip.is-full,.hermes-ci-pip.is-busy-warn{background:#d64545}
.hermes-ci-pip.is-offline{background:transparent;box-shadow:inset 0 0 0 1px rgba(255,255,255,.34)}
.hermes-ci-pip.is-warn{background:transparent;box-shadow:inset 0 0 0 1px #d64545}
.hermes-ci-pip.is-warn.is-busy-warn{background:#d64545}
.hermes-ci-number{font-variant-numeric:tabular-nums;color:#2ea043;font-size:10px}
.hermes-ci-divider{width:1px;height:9px;background:rgba(255,255,255,.16)}
.hermes-ci-panel{font-size:12px;padding:12px 14px;color:var(--ui-text-primary,#e6e6ea)}
.hermes-ci-head{display:flex;justify-content:space-between;font-weight:600;margin-bottom:8px}
.hermes-ci-head>span:last-child{font-weight:400;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-panel section{margin-top:10px}
.hermes-ci-section-head{display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid rgba(255,255,255,.08);margin-bottom:4px}
.hermes-ci-section-head b{font-size:12px;width:44px}
.hermes-ci-section-head>.hermes-ci-grid{zoom:1.5}
.hermes-ci-section-head>span:last-child{margin-left:auto;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-row{display:grid;grid-template-columns:180px minmax(0,1fr) 44px;align-items:center;gap:8px;padding:3px 0}
.hermes-ci-name,.hermes-ci-labels{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-ci-row-detail{display:flex;gap:6px;align-items:center;min-width:0}
.hermes-ci-slot-action{display:inline-flex;flex:none;align-items:center;justify-content:center;width:12px;height:12px;padding:0;border:0;background:none;color:inherit}
button.hermes-ci-slot-action{cursor:pointer}
.hermes-ci-slot-action .hermes-ci-grid{zoom:1.5}
.hermes-ci-slot-action:focus-visible{outline:1px solid #d08a1e;outline-offset:2px}
.hermes-ci-labels{color:#6f6f78;font-size:11px}
.hermes-ci-count{text-align:right;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-elastic-strip{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(3,4px);grid-auto-columns:4px;gap:1px;flex:none;max-width:45%;overflow:hidden}
.hermes-ci-elastic-strip i{display:block;width:4px;height:4px;border-radius:1px;background:#2ea043}
.hermes-ci-offline-name{font:inherit;color:inherit;padding:0;border:0;background:none}
button.hermes-ci-offline-name{cursor:pointer}
button.hermes-ci-offline-name:hover{text-decoration:underline}
.hermes-ci-note{color:#7b7b84;font-size:11px;padding:3px 0;overflow-wrap:anywhere}
.hermes-ci-panel>.hermes-ci-note{margin-top:10px}
[data-slot="runners-chip"]{white-space:nowrap}
.hermes-fleet-chipgroups{display:inline-flex;align-items:center;gap:15px}
.hermes-fleet-chippool{display:inline-flex;align-items:center;gap:4px}
.hermes-fleet-chippool:empty{display:none}
.hermes-fleet-chipgroup{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(2,4px);grid-auto-columns:4px;gap:1px;padding:1px;border-radius:2px}
.hermes-fleet-chipgroup.is-hub{box-shadow:0 0 0 1px rgba(255,255,255,.32)}
.hermes-fleet-chipgroup.is-lost{box-shadow:0 0 0 1px #d64545}
.hermes-fleet-chipgroup.is-trouble-bad{box-shadow:0 0 0 1px #d64545;background:rgba(214,69,69,.18)}
.hermes-fleet-chipgroup.is-trouble-warn{box-shadow:0 0 0 1px #d08a1e;background:rgba(208,138,30,.14)}
.hermes-fleet-pip{width:4px;height:4px;border-radius:1px;background:rgba(255,255,255,.14)}
.hermes-fleet-pip.is-busy{background:#2ea043}
.hermes-fleet-pip.is-lost{background:#d64545}
.hermes-fleet-pip.is-thr{background:repeating-linear-gradient(45deg,transparent 0 1px,#d08a1e 1px 2.2px)}
.hermes-fleet-pip.is-drain{background:#388bfd}
.hermes-fleet-pip.is-gone{background:transparent;box-shadow:inset 0 0 0 1px rgba(56,139,253,.35)}
.hermes-fleet-pip.is-boot{background:transparent;box-shadow:inset 0 0 0 1px #d4a72c}
.hermes-fleet-pip.is-booted{background:#d4a72c}
@keyframes hermes-fleet-launch-pulse{50%{opacity:.35}}
.hermes-fleet-chipgroup.is-launching{animation:hermes-fleet-launch-pulse 1.4s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.hermes-fleet-chipgroup.is-launching{animation:none}}
.hermes-fleet{display:flex;flex-direction:column;gap:3px;font-size:12px;padding:4px}
.hermes-fleet>:not(.hermes-fleet-gw){contain:inline-size}
.hermes-fleet-head{display:flex;justify-content:space-between;margin-top:8px;font-weight:600;text-transform:uppercase;font-size:11px;color:var(--ui-text-secondary)}
.hermes-fleet-head:first-child{margin-top:0}
.hermes-fleet-refreshing{font-weight:400;text-transform:none;color:var(--ui-text-tertiary)}
.hermes-fleet-stale-banner{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:4px 0;padding:4px 8px;border:1px solid rgba(208,138,30,.45);border-radius:4px;background:rgba(208,138,30,.12);color:#e3b341;font-size:11px}
.hermes-fleet-retry{flex-shrink:0;padding:1px 7px;border:1px solid rgba(208,138,30,.6);border-radius:3px;background:transparent;color:inherit;font:inherit;font-weight:600;cursor:pointer}
.hermes-fleet-retry:hover:not(:disabled){background:rgba(208,138,30,.2)}
.hermes-fleet-retry:disabled{opacity:.55;cursor:default}
.hermes-fleet-gw.is-snapshot-stale{opacity:.65}
.hermes-fleet-row{display:grid;grid-template-columns:150px minmax(0,1fr) 44px;column-gap:8px;align-items:center;min-height:20px}
.hermes-fleet-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-fleet-slots{display:flex;flex-wrap:wrap;align-items:center;gap:2px}
.hermes-fleet-waiting{margin-left:6px;font-size:11px;white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-count{text-align:right;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-meta,.hermes-fleet-warning{grid-column:2/4;font-size:11px;color:var(--ui-text-tertiary)}
.hermes-fleet-meta:empty{display:none}
.hermes-fleet-load{grid-column:2/4;display:flex;flex-wrap:wrap;gap:10px;font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-fleet-load.is-none,.hermes-fleet-load.is-stale{color:var(--ui-text-tertiary)}
.hermes-fleet-meter{display:inline-flex;align-items:center;gap:3px;white-space:nowrap}
.hermes-fleet-bar{display:inline-block;width:36px;height:5px;border-radius:3px;background:var(--ui-stroke-secondary);overflow:hidden}
.hermes-fleet-bar>span{display:block;height:100%;background:var(--ui-text-secondary)}
.hermes-fleet-bar.is-high>span{background:#d9822b}
.hermes-fleet-bar.is-bad>span{background:#d64545}
.hermes-fleet-bar.is-warn>span{background:#d08a1e}
.hermes-fleet-warning{color:var(--ui-text-secondary)}
.hermes-fleet-group-head{display:grid;grid-template-columns:12px 10px minmax(0,1fr) auto 44px;column-gap:6px;align-items:center;width:100%;min-height:22px;padding:0;border:0;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
.hermes-fleet-group-head:hover{background:var(--chrome-action-hover)}
.hermes-fleet-group-name{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-fleet-group-meta{font-size:11px;color:var(--ui-text-tertiary);white-space:nowrap}
.hermes-fleet-chev{color:var(--ui-text-tertiary);font-size:10px}
.hermes-fleet-group>.hermes-fleet-row{padding-left:18px}
.hermes-fleet-gw{display:grid;grid-template-columns:repeat(8,max-content) minmax(max-content,1fr) max-content;row-gap:3px}
.hermes-fleet-gw>.hermes-fleet-row,.hermes-fleet-cols{display:grid;grid-column:1/-1;grid-template-columns:subgrid;column-gap:16px;align-items:center;white-space:nowrap}
.hermes-fleet-gw>.hermes-fleet-row>*{grid-row:1}
.hermes-fleet-cols{font-size:10px;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary)}
.hermes-fleet-cols>[data-col=waiting],.hermes-fleet-cols>[data-col=ineligible],.hermes-fleet-cols>[data-col=count],.hermes-fleet-cols>[data-col=tok]{text-align:right}
.hermes-fleet-gw .hermes-fleet-name{grid-column:1;max-width:260px;display:flex;align-items:center;gap:6px}
.hermes-fleet-machine-name{min-width:0;overflow:hidden;text-overflow:ellipsis}
.hermes-fleet-drain-label{flex-shrink:0;font-size:10px;opacity:.75}
.hermes-fleet-row.is-trouble-bad{background:rgba(214,69,69,.09);border-radius:4px}
.hermes-fleet-row.is-trouble-bad .hermes-fleet-machine-name{color:#f85149;font-weight:600}
.hermes-fleet-row.is-trouble-warn .hermes-fleet-machine-name{color:#e3a008}
.hermes-fleet-trouble-dot{flex-shrink:0;width:6px;height:6px;border-radius:50%}
.hermes-fleet-trouble-dot.is-bad{background:#d64545}
.hermes-fleet-trouble-dot.is-warn{background:#d08a1e}
.hermes-fleet-trouble-badge{flex-shrink:0;font-size:9px;font-weight:700;letter-spacing:.03em;padding:1px 5px;border-radius:3px;line-height:1.3;cursor:help}
.hermes-fleet-trouble-badge.is-bad{background:rgba(214,69,69,.22);color:#ff7b72;border:1px solid rgba(214,69,69,.55)}
.hermes-fleet-trouble-badge.is-warn{background:rgba(208,138,30,.2);color:#e3b341;border:1px solid rgba(208,138,30,.5)}
.hermes-fleet-gw .hermes-fleet-slots{grid-column:2;flex-wrap:nowrap}
.hermes-fleet-gw .hermes-fleet-cell{font-size:11px;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-gw .hermes-fleet-waiting{grid-column:3;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-ineligible{grid-column:4;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-meter{display:flex;gap:6px}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=cpu]{grid-column:5}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=ram]{grid-column:6}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=disk]{grid-column:7}
.hermes-fleet-gw .hermes-fleet-meter.is-stale,.hermes-fleet-gw .hermes-fleet-meter.is-none{color:var(--ui-text-tertiary)}
.hermes-fleet-gw .hermes-fleet-meter.is-trouble{color:#f85149}
.hermes-fleet-gw .hermes-fleet-meter.is-disk-bad{color:#ff7b72;font-weight:600}
.hermes-fleet-gw .hermes-fleet-meter.is-disk-warn{color:#e3b341}
.hermes-fleet-gw .hermes-fleet-num{flex:1;text-align:right}
.hermes-fleet-gw .hermes-fleet-info{grid-column:10;margin-left:-8px;position:relative;box-sizing:border-box;width:13px;height:13px;border:1px solid var(--ui-text-tertiary);border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font:italic 600 9px/1 Georgia,serif;color:var(--ui-text-secondary);cursor:help}
.hermes-fleet-gw .hermes-fleet-info.is-empty{visibility:hidden}
.hermes-fleet-gw .hermes-fleet-info:hover::after,.hermes-fleet-gw .hermes-fleet-info:focus-visible::after{content:attr(data-tip);position:absolute;right:-2px;top:calc(100% + 5px);z-index:5;padding:3px 7px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font:normal 400 11px/1.4 system-ui,sans-serif;white-space:normal;width:max-content;max-width:min(480px,calc(100vw - 32px));overflow-wrap:anywhere;box-shadow:0 2px 8px rgba(0,0,0,.35);pointer-events:none}
.hermes-fleet-gw .hermes-fleet-info:hover,.hermes-fleet-gw .hermes-fleet-info:focus-visible{border-color:var(--ui-text-secondary);color:inherit;outline:none}
.hermes-fleet-gw .hermes-fleet-count{grid-column:9}
.hermes-fleet-gw .hermes-fleet-tok{grid-column:8;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-tok.is-none{color:var(--ui-text-tertiary)}
.hermes-fleet-note,.hermes-fleet-foot{font-size:11px;color:var(--ui-text-tertiary)}
.hermes-fleet-foot{margin-top:8px}
.hermes-fleet-pop{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:2px 0 4px;padding:6px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg)}
.hermes-fleet-pop-title{font-weight:600}
.hermes-fleet-pop button{font-size:11px}
.hermes-fleet-pop button:disabled{opacity:.55}
.hermes-fleet-slot{display:inline-block;width:10px;height:10px;border-radius:2px;border:1px solid var(--ui-text-tertiary);padding:0;background:transparent}
button.hermes-fleet-slot{cursor:pointer}
.hermes-fleet-slot.is-throttled{position:relative;border-color:#d08a1e;background-image:linear-gradient(45deg,transparent calc(50% - .6px),#d08a1e calc(50% - .6px),#d08a1e calc(50% + .6px),transparent calc(50% + .6px)),linear-gradient(-45deg,transparent calc(50% - .6px),#d08a1e calc(50% - .6px),#d08a1e calc(50% + .6px),transparent calc(50% + .6px))}
.hermes-fleet-slot.is-busy.is-throttled{background-color:var(--ui-accent);border-color:var(--ui-accent);background-image:linear-gradient(45deg,transparent calc(50% - .6px),var(--ui-bg,#fff) calc(50% - .6px),var(--ui-bg,#fff) calc(50% + .6px),transparent calc(50% + .6px)),linear-gradient(-45deg,transparent calc(50% - .6px),var(--ui-bg,#fff) calc(50% - .6px),var(--ui-bg,#fff) calc(50% + .6px),transparent calc(50% + .6px))}
.hermes-fleet-throttle{display:flex;align-items:center;gap:8px;font-size:11px;color:var(--ui-text-secondary);margin:2px 0 4px}
.hermes-fleet-throttle input[type=range]{width:120px;flex-shrink:0}
.hermes-fleet-chipbar{position:relative}
.hermes-fleet-chipcut{position:absolute;right:0;top:0;height:100%;background:repeating-linear-gradient(45deg,transparent 0 2px,#d08a1e 2px 3px)}
.hermes-fleet-slot.is-busy{background:var(--ui-accent);border-color:var(--ui-accent)}
.hermes-fleet-slot.is-offline,.hermes-fleet-slot.is-unknown{border-style:dotted;opacity:.6}
.hermes-fleet-slot.is-draining{background:repeating-linear-gradient(45deg,transparent 0 2px,var(--ui-text-tertiary) 2px 3px)}
.hermes-fleet-slot.is-lost{background:#d64545;border-color:#d64545}
.hermes-fleet-row.is-asleep .hermes-fleet-name,.hermes-fleet-row.is-unknown .hermes-fleet-name{color:var(--ui-text-tertiary)}
.hermes-fleet-timeline{margin-top:6px;font-size:10px;color:var(--ui-text-tertiary)}
.hermes-fleet-tl-track{position:relative;margin:0 2px;border-bottom:1px solid var(--ui-stroke-secondary)}
.hermes-fleet-tl-grid{position:absolute;top:0;bottom:0;border-left:1px dotted var(--ui-stroke-secondary)}
.hermes-fleet-tl-tick{position:absolute;width:4px;height:8px;margin-left:-2px;border-radius:1px;cursor:help}
.hermes-fleet-tl-tick:hover{z-index:1;outline:1px solid var(--ui-text-primary,currentColor);outline-offset:1px}
.hermes-fleet-timeline .is-launched{background:#d4a72c}
.hermes-fleet-timeline .is-ready{background:#2ea043}
.hermes-fleet-timeline .is-draining{background:#388bfd}
.hermes-fleet-timeline .is-removed{background:#d64545}
.hermes-fleet-tl-axis{position:relative;height:13px;margin:1px 2px 0;font-variant-numeric:tabular-nums}
.hermes-fleet-tl-axis>span{position:absolute;top:0;white-space:nowrap}
.hermes-fleet-tl-legend{display:flex;justify-content:flex-end;flex-wrap:wrap;gap:2px 10px}
.hermes-fleet-tl-legend>span{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.hermes-fleet-tl-key{display:inline-block;width:4px;height:8px;border-radius:1px}
`

export default {
  id: 'runners',
  version: RUNNERS_VERSION,
  name: 'Runners',
  description: 'Gateway and CI workers: fixed slots per machine and what is running in them.',
  register(ctx) {
    grafanaOs = ctx.os
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 6, render: () => h(Runners, { ctx }) })
    ctx.register({ id: 'ci-chip', area: STATUSBAR_AREAS.right, order: 7, render: () => h(CI, { ctx }) })
    ctx.register({ id: 'show-ci', area: PALETTE_AREA, data: {
      id: 'show-ci', label: 'Show CI', keywords: ['ci', 'github', 'actions', 'builds'],
      run: () => window.dispatchEvent(new window.Event('hermes-show-ci'))
    } })
    ctx.register({
      id: 'show-runners',
      area: PALETTE_AREA,
      data: {
        id: 'show-runners', label: 'Show runners', keywords: ['runners', 'workers', 'slots', 'gateways'],
        run: () => window.dispatchEvent(new window.Event('hermes-show-runners'))
      }
    })
  }
}