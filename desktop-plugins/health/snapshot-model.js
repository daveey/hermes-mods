export const POLL_MS = 15_000
export const WINDOWS = ['1h', '24h', '7d']

export function fmtTokens(n) {
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)}B`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}k`
  return String(Math.round(n))
}

export const CANONICAL_DOMAIN_ORDER = [
  'aurora-cp', 'worker-fleet', 'hub-core', 'kanban-lanes',
  'llm-pool', 'mac-fleet', 'e2e-ci', 'telemetry-self'
]

const DOMAIN_FALLBACK_NAMES = {
  'aurora-cp': 'Aurora CP & Postgres RDS',
  'worker-fleet': 'Worker Fleet & Autoscaler',
  'hub-core': 'Hub Core & Always-On',
  'kanban-lanes': 'Kanban Lanes & Vetter',
  'llm-pool': 'LLM Pool & Quota Runway',
  'mac-fleet': 'Mac Fleet & Agy Sweeper',
  'e2e-ci': 'E2E Canaries & CI',
  'telemetry-self': 'Telemetry & Observability'
}

export const STATUS_RANK = { unknown: 0, healthy: 1, degraded: 2, critical: 3 }
export const STATUS_COLOR = {
  healthy: 'var(--hh-ok)',
  degraded: 'var(--hh-warn)',
  critical: 'var(--hh-crit)',
  unknown: 'var(--hh-unk)'
}

export const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))

export const validScore = value => Number.isFinite(value) && value >= 0 && value <= 100

export function scoreColor(score) {
  if (!validScore(score)) return 'var(--muted-foreground)'
  if (score >= 85) return STATUS_COLOR.healthy
  if (score >= 55) return STATUS_COLOR.degraded
  if (score >= 30) return '#fb923c'
  return STATUS_COLOR.critical
}

export const textField = value => typeof value === 'string' ? value.trim() : ''
export const list = value => Array.isArray(value) ? value : []
export function normalizeStatus(raw) {
  const s = str(raw).trim().toLowerCase()
  if (s === 'healthy' || s === 'ok' || s === 'up' || s === 'green' || s === 'pass') return 'healthy'
  if (s === 'degraded' || s === 'warn' || s === 'warning' || s === 'amber' || s === 'yellow') return 'degraded'
  if (s === 'critical' || s === 'crit' || s === 'error' || s === 'down' || s === 'unhealthy' || s === 'red' || s === 'fail') return 'critical'
  return 'unknown'
}

export function normalizeLens(raw) {
  const s = str(raw).trim().toLowerCase()
  if (s === 'crash' || s === 'crashes' || s === 'restarts') return 'crashes'
  if (s === 'stuck' || s === 'stalled') return 'stuck'
  if (s === 'slow' || s === 'saturated') return 'slow'
  return s || 'crashes'
}

export function downsampleUptimeStrip(strip, targetLen = 12) {
  const src = Array.isArray(strip) && strip.length ? strip.map(normalizeStatus) : []
  if (!src.length) return Array(targetLen).fill('unknown')
  if (src.length === targetLen) return src
  const out = []
  for (let i = 0; i < targetLen; i++) {
    const start = Math.floor((i * src.length) / targetLen)
    const end = Math.max(start + 1, Math.floor(((i + 1) * src.length) / targetLen))
    let worst = 'unknown'
    for (let j = start; j < end && j < src.length; j++) {
      if (STATUS_RANK[src[j]] > STATUS_RANK[worst]) worst = src[j]
    }
    out.push(worst)
  }
  return out
}

export function sortIncidents(incidents) {
  if (!Array.isArray(incidents)) return []
  return incidents.filter(i => i && typeof i === 'object').sort((a, b) => {
    const ra = STATUS_RANK[normalizeStatus(a?.severity)] ?? 0
    const rb = STATUS_RANK[normalizeStatus(b?.severity)] ?? 0
    return rb !== ra ? rb - ra : str(a?.component || a?.title).localeCompare(str(b?.component || b?.title))
  })
}

export function chipSummary(snapshot, error = null) {
  if (!snapshot) {
    return {
      status: error ? 'critical' : 'unknown',
      label: error ? 'Health · Offline' : 'Health · …',
      slots: Array(12).fill(error ? 'critical' : 'unknown'),
      title: error ? `Hermes Fleet Health — unreachable (${error})` : 'Hermes Fleet Health — loading'
    }
  }
  const isProxyFallback = snapshot.sources?.proxy?.ok === false
  let status = normalizeStatus(snapshot.status)
  const incs = Array.isArray(snapshot.incidents) ? snapshot.incidents : []
  const critCount = incs.filter(i => normalizeStatus(i?.severity) === 'critical').length
  const warnCount = incs.filter(i => normalizeStatus(i?.severity) === 'degraded').length
  let label = 'Health · OK'
  if (isProxyFallback) { status = 'critical'; label = 'Health · Offline' }
  else if (critCount > 0) label = `Health · ${critCount} crit`
  else if (warnCount > 0) label = `Health · ${warnCount} warn`
  else if (status === 'critical') label = 'Health · CRIT'
  else if (status === 'degraded') label = 'Health · WARN'
  else if (status === 'unknown') label = 'Health · —'
  if (error && !isProxyFallback && status === 'healthy') status = 'degraded'
  const slots = downsampleUptimeStrip(snapshot.uptime_strip, 12)
  const scoreTxt = snapshot.score != null ? ` · Score ${snapshot.score}/100` : ''
  const errNote = error ? `\nLast poll error: ${error}` : ''
  return {
    status, label, slots,
    title: `Hermes Fleet Health (${status.toUpperCase()}${scoreTxt})\n${critCount} critical · ${warnCount} warnings — click to toggle dashboard\nScore averages domain health; severity follows the worst domain.${errNote}`
  }
}

export function buildFallbackSnapshot(reason, window = '24h') {
  const nowIso = new Date().toISOString()
  const detail = str(reason || 'Cannot reach /api/plugins/health/snapshot on hermes-hub')
  const domains = {}
  for (const id of CANONICAL_DOMAIN_ORDER) {
    const s = id === 'telemetry-self'
    domains[id] = {
      id, name: DOMAIN_FALLBACK_NAMES[id] || id, status: s ? 'critical' : 'unknown',
      score: s ? 0 : null, unhealthy_checks: s ? 1 : 0, total_checks: s ? 1 : 0,
      headline: { label: s ? 'Bridge Status' : 'Telemetry', value: s ? 'Unreachable' : 'Offline', delta: 'no reply' },
      sparkline: { label: 'Availability', unit: '', warn_threshold: null, crit_threshold: null, points: [], timestamps: [] },
      sub_chips: [{ label: s ? 'Proxy/bridge offline' : 'No telemetry', tone: s ? 'crit' : 'neutral' }],
      checks: s ? [{ name: 'TelemetryBridgeUnreachable', status: 'critical', value: 'unreachable', threshold: 'HTTP 200', detail, source: '/api/plugins/health/snapshot' }] : []
    }
  }
  return {
    schema_version: 'hermes-health/v1', status: 'critical', score: 0, generated_at: nowIso, cache_age_ms: 0, window,
    sources: { proxy: { ok: false, error: detail } },
    uptime_strip: [...Array(23).fill('unknown'), 'critical'],
    lenses: {
      crashes: { status: 'critical', count: 1, headline: 'Telemetry unreachable', items: ['TelemetryBridgeUnreachable'] },
      stuck: { status: 'unknown', count: 0, headline: 'No telemetry data', items: [] },
      slow: { status: 'unknown', count: 0, headline: 'No telemetry data', items: [] }
    },
    incidents: [{
      id: 'telemetry-bridge-unreachable', severity: 'critical', lens: 'crashes', domain: 'telemetry-self',
      component: 'TelemetryBridgeUnreachable', host: 'hermes-hub', title: 'TelemetryBridgeUnreachable',
      detail, since: nowIso, repair_card_id: null, source: 'desktop-plugins/health/plugin.js'
    }],
    domains
  }
}

// Producer values and thresholds already include units; never invent budgets.
export function latencySlaChecks(domain) {
  return list(domain?.checks).filter(c => c && normalizeLens(c.lens) === 'slow' &&
    /(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\/|lane[_ -]?deck|session[_ -]?panel/i.test([c.id, c.name].join(' ')))
}

export const hasLatencySlaValue = value =>
  typeof value === 'number' ? Number.isFinite(value) && value >= 0 : typeof value === 'string' && value.trim() !== ''
export const completeLatencySla = check => hasLatencySlaValue(check?.value) && hasLatencySlaValue(check?.threshold)

// Coverage describes producer rows, not health: never synthesize measurements or budgets.
export function missingLatencySlaCoverage(snapshot) {
  const checks = orderedDomains(snapshot).flatMap(latencySlaChecks).filter(completeLatencySla)
  const identities = checks.map(c => [c.id, c.name].join(' '))
  return [
    ['Per-endpoint', /(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\//i],
    ['Lane Deck', /lane[_ -]?deck(?:[_ -]?load)?/i],
    ['Session panel', /session[_ -]?panel(?:[_ -]?load)?/i]
  ].filter(([, pattern]) => !identities.some(id => pattern.test(id))).map(([label]) => label)
}

export function orderedDomains(snapshot, { unhealthyOnly = false } = {}) {
  const map = snapshot?.domains && typeof snapshot.domains === 'object' ? snapshot.domains : {}
  const keys = [...CANONICAL_DOMAIN_ORDER.filter(k => map[k]), ...Object.keys(map).filter(k => !CANONICAL_DOMAIN_ORDER.includes(k))]
  const list = keys.map(k => ({ id: k, ...map[k] }))
  return unhealthyOnly ? list.filter(d => normalizeStatus(d.status) !== 'healthy') : list
}

// Unknown telemetry sorts ahead of healthy, but below confirmed degradation.
export const LANE_RANK = { healthy: 0, unknown: 1, degraded: 2, critical: 3 }
export const mqTone = queue => str(queue?.status).toLowerCase() === 'idle' ? 'healthy' : normalizeStatus(queue?.status)
export const laneRank = lane => Math.max(
  LANE_RANK[normalizeStatus(lane.status)], LANE_RANK[mqTone(lane.merge_queue)],
  lane.cb_tripped === true || lane.merge_queue?.blocked_or_failing === true ? 3 : 0,
  lane.paused === true || lane.throttled === true ? 2 : 0
)
export const validLaneCount = value => Number.isFinite(value) && value >= 0
export const laneCount = value => validLaneCount(value) ? String(value) : '—'

export function orderedLanes(snapshot, { unhealthyOnly = false } = {}) {
  const lanes = Array.isArray(snapshot?.lanes) ? snapshot.lanes : []
  return lanes.filter(l => l && typeof l.lane === 'string' && l.lane.trim() && (!unhealthyOnly || laneRank(l) > 0))
    .sort((a, b) => laneRank(b) - laneRank(a) || a.lane.localeCompare(b.lane))
}

export function formatQueueAge(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—'
  const s = Math.floor(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  return h < 24 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`
}

export function formatAge(isoOrMs, nowMs = Date.now()) {
  if (!isoOrMs) return '—'
  const ts = typeof isoOrMs === 'number' ? (isoOrMs > 1e11 ? isoOrMs : isoOrMs * 1000) : Date.parse(String(isoOrMs))
  if (!Number.isFinite(ts)) return '—'
  const s = Math.max(0, Math.floor((nowMs - ts) / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  return h < 24 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`
}

export function sparklineGeometry(points, { width = 240, height = 52, pad = 4, threshold = null } = {}) {
  const nums = Array.isArray(points) ? points.map(Number).filter(Number.isFinite) : []
  if (!nums.length) return { coords: [], linePath: '', areaPath: '', thresholdY: null, min: 0, max: 0 }
  let min = Math.min(...nums)
  let max = Math.max(...nums)
  const hasThr = threshold != null && Number.isFinite(Number(threshold))
  if (hasThr) { min = Math.min(min, Number(threshold)); max = Math.max(max, Number(threshold)) }
  const span = max - min || 1
  const innerW = width - pad * 2
  const innerH = height - pad * 2
  const coords = nums.map((v, i) => ({
    x: Number((nums.length === 1 ? width / 2 : pad + (i / (nums.length - 1)) * innerW).toFixed(1)),
    y: Number((pad + innerH - ((v - min) / span) * innerH).toFixed(1)),
    value: v, index: i
  }))
  const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x},${c.y}`).join(' ')
  const areaPath = `${linePath} L${coords[coords.length - 1].x},${height - pad} L${coords[0].x},${height - pad} Z`
  const thresholdY = hasThr ? Number((pad + innerH - ((Number(threshold) - min) / span) * innerH).toFixed(1)) : null
  return { coords, linePath, areaPath, thresholdY, min, max }
}

export function snapshotFreshness(snapshot, error, win, lastSyncAt) {
  if (!snapshot) return 'Waiting for telemetry'
  if (snapshot.sources?.proxy?.ok === false || snapshot.sources?.telemetry_bridge?.ok === false) return 'Telemetry offline'
  const cacheAge = snapshot.cache_age_ms
  const generated = Date.parse(snapshot.generated_at)
  const age = Math.max(0, Number.isFinite(generated) ? Date.now() - generated : 0,
    Number.isFinite(cacheAge) && cacheAge >= 0 ? cacheAge + (lastSyncAt ? Date.now() - lastSyncAt : 0) : 0)
  const otherWindow = WINDOWS.includes(snapshot.window) && snapshot.window !== win
  const stale = error || otherWindow || age >= 2 * POLL_MS
  const ageLabel = age ? ` · ${formatQueueAge(age / 1000)} old` : ''
  if (stale) return `Stale · cached snapshot${otherWindow ? ` (${snapshot.window.toUpperCase()})` : ''}${ageLabel}`
  if (cacheAge > 0 && Number.isFinite(cacheAge)) return `Cached snapshot${ageLabel}`
  if (!Number.isFinite(generated) && cacheAge !== 0) return 'Snapshot freshness unknown'
  return `Fresh snapshot${ageLabel}`
}
