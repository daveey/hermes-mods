/**
 * Hermes Fleet Health — Precision Telemetry Control Room Desktop Plugin (`desktop-plugins/health`):
 * - Titlebar chip (`titleBar.tools.right`, order 58, span 5): beacon dot, 12-slot uptime strip, compact readout.
 * - Full Fleet Health Dashboard pane (`health:health-dashboard`, `area: 'panes'`, `placement: 'main'`, no `dock.enforce`).
 * - Command Palette entry (`health.showDashboard`, "Show Hermes Fleet Health").
 * Polls `/api/plugins/health/snapshot` on `hermes-hub` every 15s.
 */

import { atom, host, useValue } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  POLL_MS, WINDOWS, STATUS_RANK, STATUS_COLOR, str, fmtTokens, validScore, scoreColor, textField, list,
  normalizeStatus, normalizeLens, sortIncidents, chipSummary, buildFallbackSnapshot, orderedDomains,
  LANE_RANK, mqTone, laneRank, validLaneCount, laneCount, orderedLanes, formatQueueAge,
  formatAge, sparklineGeometry, snapshotFreshness, latencySlaChecks, missingLatencySlaCoverage, completeLatencySla
} from './snapshot-model.js'
import { TITLEBAR_SPAN, syncHealthStyle } from './styles.js'

export {
  POLL_MS, WINDOWS, CANONICAL_DOMAIN_ORDER, scoreColor, normalizeStatus, normalizeLens,
  downsampleUptimeStrip, sortIncidents, chipSummary, buildFallbackSnapshot, orderedDomains,
  orderedLanes, formatQueueAge, formatAge, sparklineGeometry
} from './snapshot-model.js'
export { TITLEBAR_SPAN, STYLE_ATTR, HEALTH_CSS, syncHealthStyle } from './styles.js'

const ID = 'health'
// Preserve the registered contribution ID used by existing persisted layouts.
// ctx.register namespaces the local id; data.id does not override that identity.
export const HEALTH_PANE_ID = 'health:health-dashboard'
export const VERSION = '1.2.0'
export const PANES_AREA = sdk.PANES_AREA || 'panes'
export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'
export const TITLEBAR_AREA = 'titleBar.tools.right'
export const TITLEBAR_ORDER = 58
export const PREFS_KEY = 'hermes.desktop.health.preferences.v1'
const LENS_META = [
  { id: 'crashes', aliases: ['crashes', 'crash'], title: 'Crashes & Restarts' },
  { id: 'stuck', aliases: ['stuck', 'stalled'], title: 'Stuck & Stalled' },
  { id: 'slow', aliases: ['slow', 'saturated'], title: 'Slow & Saturated' }
]

const isHidden = () => typeof document !== 'undefined' && !!document.hidden

const expansionKeys = value => [...new Set(list(value).filter(key =>
  typeof key === 'string' && /^(?:panel:(?:score|incidents|lanes|attrition)$|(?:domain|lane|incident):\s*\S)/.test(key) &&
  key.length <= 512 && !/[\u0000-\u001f\u007f]/.test(key)
))].slice(0, 512)

function readPreferences() {
  let saved
  try { saved = JSON.parse(globalThis.localStorage?.getItem(PREFS_KEY)) } catch {}
  return {
    window: WINDOWS.includes(saved?.window) ? saved.window : '24h',
    lens: LENS_META.some(meta => meta.id === saved?.lens) ? saved.lens : null,
    unhealthyOnly: saved?.unhealthyOnly === true,
    showAllIncidents: saved?.showAllIncidents === true,
    expanded: expansionKeys(saved?.expanded)
  }
}

export function pickHubConnectionId(list) {
  const items = Array.isArray(list)
    ? list.map(g => (typeof g === 'string' ? { id: g } : g)).filter(g => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find(g => g.id === 'hermes-hub')
  if (exact) return exact.id
  const named = items.find(
    g => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' &&
      /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`)
  )
  return named ? named.id : null
}

// Cache tax is orthogonal: never add it to direct waste or the MECE bar.
export function TokenAttritionPanel({ attrition: a, window = '24h', expanded = [], toggleExpanded = () => {} }) {
  if (!a) return null
  const available = a.available !== false
  const gross = a.gross_tokens
  const wastePct = a.direct_waste_pct
  const status = !available || !(gross > 0) || !Number.isFinite(wastePct) ? 'unknown'
    : wastePct >= 45 ? 'critical' : wastePct >= 25 ? 'degraded' : 'healthy'
  const open = available && expanded.includes('panel:attrition')
  const buckets = list(a.buckets).filter(b => b && typeof b === 'object')
  const groups = [['waste', 'Waste'], ['in_flight', 'Open Backlog'], ['interactive', 'Interactive'], ['shipped', 'Shipped']]
    .map(([kind, label]) => ({ kind, label, tokens: buckets.filter(b => b.kind === kind).reduce((n, b) => n + (Number.isFinite(b.tokens) ? b.tokens : 0), 0) }))
  const pct = n => Number.isFinite(n) ? `${Number(n.toFixed(1))}%` : '—'
  const share = n => gross > 0 && Number.isFinite(n) ? 100 * n / gross : gross === 0 ? 0 : NaN
  const cache = a.cache_miss_tax || {}
  const hit = cache.eligible_input_tokens > 0 ? 100 * cache.cache_read_tokens / cache.eligible_input_tokens : NaN
  const summary = available
    ? `Token Attrition (${a.window || window}) · ${fmtTokens(gross)} spent · ${pct(wastePct)} wasted (${fmtTokens(a.direct_waste_tokens)}) · ${pct(share(groups[3].tokens))} shipped · ${pct(hit)} cache hit`
    : `Token Attrition (${a.window || window}) · Unavailable${a.reason ? ` · ${str(a.reason)}` : ''}`
  let remaining = gross
  const rows = buckets.map((b, i) => {
    remaining = Number.isFinite(remaining) && Number.isFinite(b.tokens) ? Math.max(0, remaining - b.tokens) : NaN
    return jsxs('tr', { children: [
      jsx('th', { scope: 'row', children: b.label || b.id }),
      ...[fmtTokens(b.tokens), pct(share(b.tokens)), fmtTokens(remaining), fmtTokens(b.uncached_tokens)].map((text, col) => jsx('td', { children: text }, col))
    ] }, b.id || i)
  })
  return jsxs('section', { className: 'hh-attrition', 'data-status': status, 'aria-label': 'Token Attrition', children: [
    jsxs('div', { className: 'hh-attrition-summary', children: [
      jsx('span', { className: 'hh-dot', style: { background: STATUS_COLOR[status] } }),
      pill(status.toUpperCase(), status),
      jsx('span', { className: 'hh-mono hh-attrition-text', children: summary }),
      available ? disclosure('Details', open, () => toggleExpanded('panel:attrition')) : null
    ] }),
    open ? jsxs('div', { className: 'hh-attrition-details', children: [
      jsx('div', { className: 'hh-attrition-bar', role: 'img', 'aria-label': groups.map(g => `${g.label}: ${pct(share(g.tokens))}`).join(' · '), children: groups.map(g => jsx('span', {
        'data-kind': g.kind, style: { width: `${Math.max(0, Math.min(100, share(g.tokens) || 0))}%` }, title: `${g.label}: ${fmtTokens(g.tokens)} (${pct(share(g.tokens))})`
      }, g.kind)) }),
      jsx('div', { className: 'hh-attrition-legend', children: groups.map(g => jsx('span', { 'data-kind': g.kind, children: `${g.label} ${pct(share(g.tokens))}` }, g.kind)) }),
      jsx('div', { className: 'hh-lane-scroll', children: jsxs('table', { className: 'hh-waterfall hh-mono', children: [
        jsx('caption', { children: 'MECE Token Waterfall' }),
        jsx('thead', { children: jsx('tr', { children: ['Bucket', 'Tokens', '% Gross', 'Remaining', 'Uncached'].map(label => jsx('th', { scope: 'col', children: label }, label)) }) }),
        jsx('tbody', { children: rows })
      ] }) }),
      jsx('div', { className: 'hh-attrition-tax', children: `Orthogonal Prompt-Cache Tax · ${fmtTokens(cache.tokens)} (${pct(cache.pct)} of gross) vs ${pct(cache.target_hit_pct)} target · ${pct(hit)} cache hit · Not included in waste. Uncached per bucket is unavailable when shown as —.` })
    ] }) : null
  ] })
}

export function LaneHealthTable({ snapshot, unhealthyOnly = false, expanded = [], toggleExpanded = () => {} }) {
  const allLanes = orderedLanes(snapshot)
  const lanes = unhealthyOnly ? allLanes.filter(lane => laneRank(lane) > 0) : allLanes
  const open = expanded.includes('panel:lanes')
  const critical = allLanes.filter(lane => laneRank(lane) === LANE_RANK.critical).length
  const degraded = allLanes.filter(lane => laneRank(lane) === LANE_RANK.degraded).length
  const total = field => allLanes.reduce((sum, lane) => validLaneCount(lane[field])
    ? (sum ?? 0) + lane[field] : sum, null)
  const summary = `${allLanes.length} lanes · ${critical} critical · ${degraded} degraded · ${laneCount(total('running'))} running · ${laneCount(total('blocked'))} blocked`
  const columns = ['Lane', 'Status', 'Run/max', 'Ready', 'Blocked', 'Asks', 'MQ depth', 'Oldest MQ age', 'MQ status']
  return jsxs('section', {
    className: 'hh-panel', 'aria-label': 'Lane & Merge Queue Health', 'data-slot': 'health-lanes',
    children: [
      jsxs('div', { className: 'hh-panel-hd', children: [
        disclosure('Lane & Merge Queue Health', open, () => toggleExpanded('panel:lanes')),
        jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: summary })
      ] }),
      !open ? null : lanes.length ? jsx('div', { className: 'hh-lane-scroll', children: jsxs('table', {
        className: 'hh-lane-table hh-mono', 'aria-label': 'Lane & Merge Queue Health',
        children: [
          jsx('thead', { children: jsx('tr', { children: columns.map(label => jsx('th', { scope: 'col', children: label }, label)) }) }),
          jsx('tbody', { children: lanes.flatMap(lane => {
            const queue = lane.merge_queue
            const status = normalizeStatus(lane.status)
            const queueStatus = mqTone(queue)
            const key = `lane:${lane.lane}`
            const open = expanded.includes(key)
            const flags = [
              [lane.cb_tripped, 'CB', 'critical', 'Circuit breaker tripped'],
              [lane.paused, 'PAUSED', 'degraded', 'Lane paused'],
              [lane.throttled, 'THROT', 'degraded', 'Lane throttled']
            ]
            return [jsxs('tr', { 'data-lane': lane.lane, children: [
              jsx('th', { scope: 'row', title: str(lane.detail), children: disclosure(lane.lane, open, () => toggleExpanded(key)) }),
              jsxs('td', { title: str(lane.detail), children: [
                pill(status.toUpperCase(), status),
                ...flags.filter(([enabled]) => enabled === true).map(([, label, tone, title]) => pill(label, tone, title))
              ] }),
              jsx('td', { children: `${laneCount(lane.running)}/${laneCount(lane.max_concurrency)}` }),
              jsx('td', { children: laneCount(lane.ready) }),
              jsx('td', { children: laneCount(lane.blocked) }),
              jsx('td', { children: laneCount(lane.open_asks) }),
              jsx('td', { children: laneCount(queue?.depth) }),
              jsx('td', { children: formatQueueAge(queue?.oldest_age_seconds) }),
              jsxs('td', { title: str(queue?.detail), children: [
                pill((str(queue?.status).toLowerCase() === 'idle' ? 'idle' : queueStatus).toUpperCase(), queueStatus),
                queue?.blocked_or_failing === true ? pill('HELD', 'critical', 'Merge queue blocked or failing') : null
              ] })
            ] }, key), open ? jsx('tr', { children: jsx('td', {
              colSpan: columns.length, className: 'hh-lane-detail',
              children: jsxs('div', { className: 'hh-inline-detail', children: [
                detailText(lane.detail || 'Lane detail unknown'),
                detailText(queue?.detail || 'Merge queue detail unknown'),
                queue?.source ? detailText(queue.source) : null
              ] })
            }) }, `${key}:detail`) : null]
          }) })
        ]
      }) }) : jsx('div', { style: { padding: '12px 14px', color: 'var(--muted-foreground)' },
        children: allLanes.length ? 'No unhealthy lanes.' : 'Lane telemetry unavailable.' })
    ]
  })
}

export function openHealthPane(hostRef = host, paneCtrl = null) {
  if (paneCtrl?.open) return paneCtrl.open()
  hostRef?.undismissPane?.(HEALTH_PANE_ID)
  hostRef?.revealPane?.(HEALTH_PANE_ID)
  return true
}

export function closeHealthPane(hostRef = host, paneCtrl = null) {
  if (paneCtrl?.close) return paneCtrl.close()
  if (typeof hostRef?.hidePane === 'function') { hostRef.hidePane(HEALTH_PANE_ID); return true }
  return false
}

export function toggleHealthPane(hostRef = host, paneCtrl = null) {
  if (paneCtrl?.toggle) return paneCtrl.toggle()
  try {
    const vis = typeof hostRef?.paneVisibility === 'function' ? hostRef.paneVisibility(HEALTH_PANE_ID)?.get?.() : hostRef?.state?.paneVisibility?.get?.()?.[HEALTH_PANE_ID]
    if (vis && typeof hostRef?.hidePane === 'function') {
      hostRef.hidePane(HEALTH_PANE_ID)
      return false
    }
  } catch {}
  openHealthPane(hostRef)
  return true
}

// ── store ─────────────────────────────────────────────────────────────────

export function createStore(ctx) {
  const prefs = readPreferences()
  const $window = atom(prefs.window)
  const $snapshot = atom(null)
  const $error = atom(null)
  const $consecutiveFailures = atom(0)
  const $loading = atom(false)
  const $lastSyncAt = atom(0)
  const $lensFilter = atom(prefs.lens)
  const $unhealthyOnly = atom(prefs.unhealthyOnly)
  const $expanded = atom(prefs.expanded)
  const $showAllIncidents = atom(prefs.showAllIncidents)
  const savePreferences = () => {
    try {
      globalThis.localStorage?.setItem(PREFS_KEY, JSON.stringify({
        window: $window.get(), lens: $lensFilter.get(), unhealthyOnly: $unhealthyOnly.get(),
        showAllIncidents: $showAllIncidents.get(), expanded: $expanded.get()
      }))
    } catch {}
  }
  const setExpanded = keys => { $expanded.set(expansionKeys(keys)); savePreferences() }
  const toggleExpanded = key => {
    const keys = $expanded.get()
    setExpanded(keys.includes(key) ? keys.filter(item => item !== key) : [...keys, key])
  }
  const setLens = lens => { $lensFilter.set(lens); savePreferences() }
  const setUnhealthyOnly = value => { $unhealthyOnly.set(value); savePreferences() }
  const setShowAllIncidents = value => { $showAllIncidents.set(value); savePreferences() }
  const $drawer = atom(null)
  let inflight = null
  let consecutiveFailures = 0

  const conn = () => { try { return pickHubConnectionId(host.state?.gateways?.get?.()) } catch { return null } }

  const refresh = winOverride => {
    const win = WINDOWS.includes(winOverride) ? winOverride : $window.get()
    if (win !== $window.get()) {
      $window.set(win)
      savePreferences()
    }
    const connectionId = conn()
    if (!connectionId) { $error.set('No hermes-hub gateway configured'); return Promise.resolve(null) }
    if (inflight && !winOverride) return inflight
    $loading.set(true)
    const req = Promise.resolve()
      .then(() => ctx.rest(`/snapshot?window=${encodeURIComponent(win)}`, { connectionId, passive: true }))
      .then(data => {
        if (!data || typeof data !== 'object' || !data.schema_version) throw new Error('Invalid hermes-health/v1 payload')
        if ($window.get() === win) {
          consecutiveFailures = 0
          $consecutiveFailures.set(0)
          $snapshot.set(data)
          $error.set(null)
          $lastSyncAt.set(Date.now())
        }
        return data
      })
      .catch(err => {
        if ($window.get() !== win) return null
        const msg = str(err?.message || err || 'Request failed')
        consecutiveFailures += 1
        $consecutiveFailures.set(consecutiveFailures)
        $error.set(msg)
        if (consecutiveFailures >= 2 || !$snapshot.get()) $snapshot.set(buildFallbackSnapshot(msg, win))
        return null
      })
      .finally(() => {
        if (inflight === req) { inflight = null; $loading.set(false) }
      })
    inflight = req
    return req
  }

  return { $window, $snapshot, $error, $consecutiveFailures, $loading, $lastSyncAt, $lensFilter, $unhealthyOnly, $expanded, $showAllIncidents, $drawer, setExpanded, toggleExpanded, setLens, setUnhealthyOnly, setShowAllIncidents, conn, refresh }
}

// ── UI components ─────────────────────────────────────────────────────────

const pill = (label, tone = 'unknown', title) =>
  jsx('span', { className: 'hh-pill hh-mono', 'data-tone': tone, title, children: label }, label)

const disclosure = (label, open, toggle) => jsx('button', {
  type: 'button', className: 'hh-disclosure', 'aria-expanded': open, onClick: toggle,
  children: `${open ? '▾' : '▸'} ${label}`
})

function trimUrlPunctuation(value, precedingText) {
  const pairs = { ')': '(', ']': '[', '}': '{', "'": "'" }
  const proseOpeners = precedingText.match(/[([{]*'?$/)[0]
  const depth = { '(': 0, '[': 0, '{': 0 }
  const unmatched = new Set()
  for (let i = 0; i < value.length; i++) {
    const char = value[i]
    if (Object.hasOwn(depth, char)) depth[char]++
    else if (char === "'") unmatched.add(i)
    else if (Object.hasOwn(pairs, char)) {
      const opener = pairs[char]
      if (depth[opener]) depth[opener]--
      else unmatched.add(i)
    }
  }
  let end = value.length
  let nextOpener = 0
  while (end) {
    const char = value[end - 1]
    if (!/[.,!?]/.test(char)) {
      if (!unmatched.has(end - 1)) break
      const opener = proseOpeners.indexOf(pairs[char], nextOpener)
      if (opener === -1) break
      nextOpener = opener + 1
    }
    end--
  }
  return value.slice(0, end)
}

function detailText(value) {
  const parts = str(value).split(/(https?:\/\/[^\s<>"`]+)(?=$|[\s<>"`])/gi)
  return jsx('span', {
    className: 'hh-detail-text',
    children: parts.map((part, index) => {
      if (index % 2 === 0 || !/^https?:\/\/[^/]/i.test(part) || /[\\\u0000-\u001f\u007f]/.test(part)) return part
      const urlText = trimUrlPunctuation(part, parts[index - 1])
      try {
        const url = new URL(urlText)
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || !url.hostname || /^https?:\/\/[^/?#]*@/i.test(urlText)) return part
        // Only link a standalone URL, not a substring of another URL or scheme.
        if (parts[index - 1] && !/(?:^|[\s([{])["\x27`]?$/.test(parts[index - 1])) return part
        return [jsx('a', { href: urlText, target: '_blank', rel: 'noopener noreferrer', children: urlText }, index), part.slice(urlText.length)]
      } catch { return part }
    })
  })
}

function mitigationBadges(incident) {
  const mit = incident?.mitigation
  const owner = textField(mit?.owner) || 'Unknown'
  const state = textField(mit?.state) || 'Unknown'
  const title = textField(mit?.title) || textField(mit?.label) || 'Unknown'
  const cardId = textField(mit?.card_id) || textField(incident?.repair_card_id)
  const tone = state === 'done' ? 'healthy' : state === 'needs_you' ? 'critical'
    : ['blocked', 'queued'].includes(state) ? 'degraded' : 'unknown'
  return jsxs('div', { className: 'hh-chips', 'data-slot': 'health-mitigation', children: [
    pill(`Owner: ${owner}`), pill(`State: ${state}`, tone),
    jsx('span', { className: 'hh-chip', title, children: `Mitigation: ${title}` }),
    cardId ? jsx(CopyButton, { text: cardId, label: `Copy ${cardId}` }) : null
  ] })
}

function scoreTrend(snapshot) {
  // The bridge supplies ordered numeric samples when recorded history is available.
  const samples = list(snapshot.score_history)
  if (!samples.some(validScore)) return jsx('div', { children: 'No recorded score history' })
  return jsxs('div', { 'data-slot': 'health-score-history', children: [
    jsx('div', { children: 'Recorded score history' }),
    jsx('svg', {
      role: 'img', 'aria-label': 'Recorded fleet scores on a 0 to 100 scale',
      viewBox: '0 0 240 48', width: '100%', height: 48, preserveAspectRatio: 'none',
      children: samples.map((score, index) => {
        if (!validScore(score)) return null
        const width = 240 / samples.length
        const height = Math.max(1, score * 0.46)
        return jsx('rect', { x: index * width, y: 48 - height, width: width * 0.85, height,
          fill: scoreColor(score), children: jsx('title', { children: `${score}/100` }) }, index)
      })
    })
  ] })
}

function TitlebarChip({ store }) {
  const snapshot = useValue(store.$snapshot)
  const error = useValue(store.$error)
  if (!store.conn()) return null
  const m = chipSummary(snapshot, error)
  return jsxs('span', {
    className: 'hh-tb', 'data-slot': 'health-titlebar-chip', 'data-status': m.status, title: m.title, 'aria-label': m.label,
    children: [
      jsx('span', { className: 'hh-dot', style: { background: STATUS_COLOR[m.status] } }),
      jsx('span', { className: 'hh-mini-strip', 'aria-hidden': true, children: m.slots.map((s, i) => jsx('i', { style: { background: STATUS_COLOR[s] } }, i)) }),
      jsx('span', { className: 'hh-tb-lbl', children: m.label })
    ]
  })
}

function DomainSummary({ checks, sparkline, tone }) {
  const unhealthy = checks.filter(check => ['critical', 'degraded'].includes(normalizeStatus(check.status)))
  const trend = sparklineGeometry(list(sparkline?.points).filter(Number.isFinite), { width: 80, height: 22, pad: 2 })
  const point = trend.coords[0]
  if (!unhealthy.length && !point) return null
  return jsxs('div', { className: 'hh-row', children: [
    unhealthy.length ? jsx('span', {
      children: `${unhealthy.length} unhealthy ${unhealthy.length === 1 ? 'check' : 'checks'}: ${unhealthy.map(check => check.name || 'Unnamed check').join(', ')}`
    }) : null,
    point ? jsx('svg', {
      'data-slot': 'health-domain-mini-trend', role: 'img', 'aria-label': sparkline?.label || 'Trend',
      viewBox: '0 0 80 22', width: 80, height: 22,
      children: trend.coords.length === 1
        ? jsx('circle', { cx: point.x, cy: point.y, r: 2, fill: STATUS_COLOR[tone] })
        : jsx('path', { d: trend.linePath, fill: 'none', stroke: STATUS_COLOR[tone], strokeWidth: 1.75 })
    }) : null
  ] })
}

function Sparkline({ sparkline, status }) {
  const [hoverIdx, setHoverIdx] = useState(null)
  const pts = sparkline?.points || []
  const timestamps = sparkline?.timestamps || []
  const threshold = sparkline?.crit_threshold ?? sparkline?.warn_threshold ?? null
  const geom = sparklineGeometry(pts, { width: 240, height: 52, pad: 4, threshold })
  const stroke = STATUS_COLOR[normalizeStatus(status)] || 'var(--primary, #58a6ff)'
  const active = hoverIdx != null ? geom.coords[hoverIdx] : null

  if (!geom.coords.length) {
    return jsx('div', { className: 'hh-mono', style: { height: 52, display: 'flex', alignItems: 'center', fontSize: 11, color: 'var(--muted-foreground)' }, children: 'No sparkline samples' })
  }
  return jsxs('div', {
    style: { position: 'relative' }, onMouseLeave: () => setHoverIdx(null),
    children: [
      jsxs('svg', {
        viewBox: '0 0 240 52', width: '100%', height: 52, preserveAspectRatio: 'none', style: { display: 'block', overflow: 'visible' },
        children: [
          geom.thresholdY != null ? jsx('line', { x1: 4, x2: 236, y1: geom.thresholdY, y2: geom.thresholdY, stroke: 'var(--muted-foreground)', strokeWidth: 1, strokeDasharray: '3 3', opacity: 0.55 }) : null,
          jsx('path', { d: geom.areaPath, fill: stroke, opacity: 0.12 }),
          jsx('path', { d: geom.linePath, fill: 'none', stroke, strokeWidth: 1.75, strokeLinecap: 'round', strokeLinejoin: 'round' }),
          active ? jsx('circle', { cx: active.x, cy: active.y, r: 3.5, fill: stroke, stroke: 'var(--card)', strokeWidth: 1.5 }) : null,
          geom.coords.map(c => jsx('rect', { x: Math.max(0, c.x - 5), y: 0, width: 10, height: 52, fill: 'transparent', onMouseEnter: () => setHoverIdx(c.index) }, c.index))
        ]
      }),
      jsxs('div', {
        className: 'hh-mono', style: { display: 'flex', justifyContent: 'space-between', fontSize: 10.5, color: 'var(--muted-foreground)', marginTop: 2 },
        children: [
          jsx('span', { children: sparkline?.label || 'Trend' }),
          jsx('span', {
            style: active ? { color: 'var(--foreground)', fontWeight: 600 } : undefined,
            children: active
              ? `${active.value}${sparkline?.unit || ''}${timestamps[active.index] ? ` · ${timestamps[active.index]}` : ''}`
              : (threshold != null ? `limit ${threshold}${sparkline?.unit || ''}` : `${pts[pts.length - 1]}${sparkline?.unit || ''}`)
          })
        ]
      })
    ]
  })
}

export function LatencySlaSection({ snapshot }) {
  return jsxs('section', { className: 'hh-panel', 'aria-label': 'Latency SLAs', children: [
    jsx(LatencySlaCoverage, { snapshot }),
    ...orderedDomains(snapshot).map(domain => jsx(LatencySlaTable, { domain }, domain.id))
  ] })
}

export function LatencySlaCoverage({ snapshot }) {
  const missing = missingLatencySlaCoverage(snapshot)
  if (!missing.length) return null
  return jsx('p', { className: 'hh-muted', 'data-slot': 'latency-sla-unavailable',
    children: `${missing.join(', ')} SLA data unavailable. No p95 or SLA budget supplied by the telemetry producer for these categories; aggregate latency is not a substitute.` })
}

export function LatencySlaTable({ domain }) {
  const checks = latencySlaChecks(domain)
  if (!checks.length) return jsx('p', { className: 'hh-muted', children: 'Latency SLA data unavailable for this domain.' })
  return jsxs('table', { className: 'hh-sla-table', 'aria-label': 'Endpoint & side-panel latency SLAs', children: [
    jsx('caption', { children: 'Endpoint & side-panel latency SLAs' }),
    jsx('thead', { children: jsx('tr', { children: ['Endpoint / action', 'Current p95', 'SLA budget', 'Status'].map(label => jsx('th', { scope: 'col', children: label }, label)) }) }),
    jsx('tbody', { children: checks.map((c, i) => jsxs('tr', { children: [
      jsx('th', { scope: 'row', children: c.name || c.id }),
      jsx('td', { children: c.value == null || c.value === '' ? '—' : str(c.value) }),
      jsx('td', { children: c.threshold == null || c.threshold === '' ? '—' : str(c.threshold) }),
      jsx('td', { children: jsx('span', { className: 'hh-pill', 'data-tone': completeLatencySla(c) ? normalizeStatus(c.status) : 'unknown', children: completeLatencySla(c) ? normalizeStatus(c.status) : 'unknown' }) })
    ] }, c.id || i)) })
  ] })
}

function CopyButton({ text, label = 'Copy' }) {
  const [copied, setCopied] = useState(false)
  return jsx('button', {
    type: 'button', className: 'hh-btn hh-mono', style: { padding: '2px 8px', fontSize: 10.5 },
    onClick: async e => {
      e.stopPropagation()
      try {
        const clipboard = globalThis.navigator?.clipboard
        if (!clipboard?.writeText) return
        await clipboard.writeText(text)
        setCopied(true)
        setTimeout(() => setCopied(false), 1400)
      } catch {}
    },
    children: copied ? 'Copied' : label
  })
}

function DetailDrawer({ store, snapshot, win }) {
  const drawer = useValue(store.$drawer)
  if (!drawer) return null
  const close = () => store.$drawer.set(null)

  if (drawer.mode === 'api') {
    const compact = drawer.compact !== false
    const payload = compact
      ? {
          schema_version: snapshot?.schema_version, status: snapshot?.status, score: snapshot?.score,
          window: snapshot?.window || win, generated_at: snapshot?.generated_at, incidents: snapshot?.incidents || [],
          domains: Object.fromEntries(Object.entries(snapshot?.domains || {}).map(([k, d]) => [
            k, { status: d.status, score: d.score, unhealthy_checks: d.unhealthy_checks, headline: d.headline }
          ]))
        }
      : snapshot
    const jsonText = JSON.stringify(payload || {}, null, 2)
    const curlCmd = `curl -s "http://127.0.0.1:9464/v1/health/snapshot?window=${win}&compact=${compact ? '1' : '0'}" | jq .`
    return jsx('div', {
      className: 'hh-drawer-backdrop', onClick: close,
      children: jsxs('aside', {
        className: 'hh-drawer', role: 'dialog', 'aria-modal': true, 'aria-label': 'Agent API JSON', onClick: e => e.stopPropagation(),
        children: [
          jsxs('div', {
            className: 'hh-drawer-hd',
            children: [
              jsxs('div', { children: [
                jsx('span', { className: 'hh-pill hh-mono', 'data-tone': normalizeStatus(snapshot?.status), children: snapshot?.schema_version || 'hermes-health/v1' }),
                jsx('h3', { style: { margin: '6px 0 0', fontSize: 15, fontWeight: 600 }, children: 'Agent API JSON Snapshot' })
              ] }),
              jsx('button', { type: 'button', className: 'hh-btn', onClick: close, 'aria-label': 'Close drawer', children: '✕' })
            ]
          }),
          jsxs('div', {
            className: 'hh-drawer-body',
            children: [
              jsxs('div', {
                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsxs('div', { className: 'hh-seg', children: [
                    jsx('button', { type: 'button', 'aria-pressed': compact, onClick: () => store.$drawer.set({ mode: 'api', compact: true }), children: 'Compact' }),
                    jsx('button', { type: 'button', 'aria-pressed': !compact, onClick: () => store.$drawer.set({ mode: 'api', compact: false }), children: 'Full' })
                  ] }),
                  jsxs('div', { style: { display: 'flex', gap: 6 }, children: [
                    jsx(CopyButton, { text: curlCmd, label: 'Copy curl' }),
                    jsx(CopyButton, { text: jsonText, label: 'Copy JSON' })
                  ] })
                ]
              }),
              jsx('pre', { className: 'hh-code hh-mono', children: curlCmd }),
              jsx('pre', { className: 'hh-code hh-mono', children: jsonText })
            ]
          })
        ]
      })
    })
  }

  const dom = snapshot?.domains?.[drawer.domainId] || { id: drawer.domainId, name: drawer.domainId, status: 'unknown', checks: [] }
  const domStatus = normalizeStatus(dom.status)
  const domIncidents = sortIncidents((snapshot?.incidents || []).filter(i => i.domain === drawer.domainId))
  const tab = drawer.tab || 'checks'
  const curlCmd = `curl -s "http://127.0.0.1:9464/v1/health/domain/${drawer.domainId}?window=${win}" | jq .`
  const domJson = JSON.stringify(dom, null, 2)

  return jsx('div', {
    className: 'hh-drawer-backdrop', onClick: close,
    children: jsxs('aside', {
      className: 'hh-drawer', role: 'dialog', 'aria-modal': true, 'aria-label': dom.name || drawer.domainId, onClick: e => e.stopPropagation(),
      children: [
        jsxs('div', {
          className: 'hh-drawer-hd',
          children: [
            jsxs('div', { children: [
              jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 8 }, children: [
                jsx('span', { className: 'hh-pill hh-mono', 'data-tone': domStatus, children: domStatus }),
                jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: dom.id })
              ] }),
              jsx('h3', { style: { margin: '6px 0 0', fontSize: 15, fontWeight: 600 }, children: dom.name || dom.id })
            ] }),
            jsx('button', { type: 'button', className: 'hh-btn', onClick: close, 'aria-label': 'Close drawer', children: '✕' })
          ]
        }),
        jsxs('div', {
          className: 'hh-drawer-tabs', role: 'tablist',
          children: [
            jsx('button', { type: 'button', role: 'tab', 'aria-selected': tab === 'checks', onClick: () => store.$drawer.set({ ...drawer, tab: 'checks' }), children: 'Checks & PromQL' }),
            jsx('button', { type: 'button', role: 'tab', 'aria-selected': tab === 'api', onClick: () => store.$drawer.set({ ...drawer, tab: 'api' }), children: 'Agent API Snapshot' })
          ]
        }),
        jsxs('div', {
          className: 'hh-drawer-body',
          children: tab === 'checks'
            ? [
                domIncidents.length ? jsxs('div', {
                  style: { display: 'flex', flexDirection: 'column', gap: 6 },
                  children: [
                    jsx('div', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)', textTransform: 'uppercase' }, children: `Active Incidents (${domIncidents.length})` }),
                    domIncidents.map((inc, idx) => jsxs('div', {
                      className: 'hh-check', style: { borderLeft: `3px solid ${STATUS_COLOR[normalizeStatus(inc.severity)]}` },
                      children: [
                        jsxs('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }, children: [
                          jsx('strong', { style: { fontSize: 12.5 }, children: inc.component || inc.title }),
                          jsx('span', { className: 'hh-pill hh-mono', 'data-tone': normalizeStatus(inc.severity), children: normalizeStatus(inc.severity) })
                        ] }),
                        jsx('div', { style: { fontSize: 12, color: 'var(--muted-foreground)' }, children: inc.detail || inc.title }),
                        inc.repair_card_id ? jsx('div', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: `Repair card: ${inc.repair_card_id}` }) : null
                      ]
                    }, inc.id || idx))
                  ]
                }) : null,
                jsx('div', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)', textTransform: 'uppercase' }, children: `Checks (${(dom.checks || []).length})` }),
                (dom.checks || []).length
                  ? (dom.checks || []).map((chk, idx) => {
                      const st = normalizeStatus(chk.status)
                      return jsxs('div', {
                        className: 'hh-check',
                        children: [
                          jsxs('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }, children: [
                            jsx('strong', { style: { fontSize: 12.5 }, children: chk.name }),
                            jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 6 }, children: [
                              jsx('span', { className: 'hh-mono', style: { fontSize: 11.5 }, children: str(chk.value) }),
                              jsx('span', { className: 'hh-pill hh-mono', 'data-tone': st, children: st })
                            ] })
                          ] }),
                          chk.detail ? jsx('div', { style: { fontSize: 12, color: 'var(--muted-foreground)' }, children: detailText(chk.detail) }) : null,
                          chk.threshold ? jsx('div', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: `Threshold: ${chk.threshold}` }) : null,
                          chk.source ? jsxs('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginTop: 2 }, children: [
                            jsx('code', { className: 'hh-mono', style: { fontSize: 10.5, color: 'var(--muted-foreground)', overflowWrap: 'anywhere' }, children: chk.source }),
                            jsx(CopyButton, { text: chk.source, label: 'Copy' })
                          ] }) : null
                        ]
                      }, chk.name || idx)
                    })
                  : jsx('div', { style: { fontSize: 12, color: 'var(--muted-foreground)' }, children: 'No individual checks reported for this domain.' })
              ]
            : [
                jsxs('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }, children: [
                  jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: 'Agent API curl' }),
                  jsxs('div', { style: { display: 'flex', gap: 6 }, children: [
                    jsx(CopyButton, { text: curlCmd, label: 'Copy curl' }),
                    jsx(CopyButton, { text: domJson, label: 'Copy JSON' })
                  ] })
                ] }),
                jsx('pre', { className: 'hh-code hh-mono', children: curlCmd }),
                jsx('pre', { className: 'hh-code hh-mono', children: domJson })
              ]
        })
      ]
    })
  })
}

export function HealthDashboardPane({ store, onClose }) {
  const snapshot = useValue(store.$snapshot)
  const error = useValue(store.$error)
  const consecutiveFailures = useValue(store.$consecutiveFailures)
  const win = useValue(store.$window)
  const loading = useValue(store.$loading)
  const lastSyncAt = useValue(store.$lastSyncAt)
  const lensFilter = useValue(store.$lensFilter)
  const unhealthyOnly = useValue(store.$unhealthyOnly)
  const expanded = useValue(store.$expanded)
  const showAllIncidents = useValue(store.$showAllIncidents)
  const [uptimeHover, setUptimeHover] = useState(null)

  useEffect(() => {
    store.refresh()
    if (typeof window === 'undefined' || !window.addEventListener) return
    const onKey = e => { if (e.key === 'Escape') store.$drawer.set(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [store])

  const snap = snapshot || buildFallbackSnapshot('Waiting for initial telemetry snapshot…', win)
  const status = orderedDomains(snap).reduce((worst, domain) => {
    const current = normalizeStatus(domain.status)
    return STATUS_RANK[current] > STATUS_RANK[worst] ? current : worst
  }, normalizeStatus(snap.status))
  const allIncidents = sortIncidents(snap.incidents)
  const visibleIncidents = lensFilter ? allIncidents.filter(i => normalizeLens(i.lens) === lensFilter) : allIncidents
  const displayedIncidents = showAllIncidents ? visibleIncidents : visibleIncidents.slice(0, 15)
  const warnCount = allIncidents.filter(i => normalizeStatus(i.severity) === 'degraded').length
  const criticalDomains = orderedDomains(snap).filter(d => normalizeStatus(d.status) === 'critical')
  const criticalIncidents = allIncidents.filter(i => normalizeStatus(i.severity) === 'critical')
  const critCount = criticalIncidents.length
  const criticalReasons = criticalIncidents.map(i => i.component || i.title || 'Unnamed incident')
  for (const dom of criticalDomains) {
    const incidentReasons = new Set(criticalIncidents.filter(i => i.domain === dom.id).flatMap(i => [i.component, i.title]))
    const checks = list(dom.checks).filter(c => normalizeStatus(c?.status) === 'critical' && !incidentReasons.has(c.name))
    if (checks.length || !incidentReasons.size) {
      criticalReasons.push(`${dom.name || dom.id}${checks.length ? `: ${checks.map(c => c.name || 'Unnamed check').join(', ')}` : ''}`)
    }
  }
  const domains = orderedDomains(snap, { unhealthyOnly })
  const allDomainCount = orderedDomains(snap, { unhealthyOnly: false }).length
  const incidentKey = inc => `incident:${inc.id || JSON.stringify([inc.domain, inc.component, inc.title])}`
  const scoreOpen = expanded.includes('panel:score')
  const incidentsOpen = expanded.includes('panel:incidents')
  const visibleKeys = [
    'panel:score', 'panel:incidents', 'panel:lanes',
    ...(snap.token_attrition ? ['panel:attrition'] : []),
    ...domains.map(dom => `domain:${dom.id}`),
    ...displayedIncidents.map(incidentKey),
    ...orderedLanes(snap, { unhealthyOnly }).map(lane => `lane:${lane.lane}`)
  ]
  const allExpanded = visibleKeys.every(key => expanded.includes(key))
  const visibleKeySet = new Set(visibleKeys)
  const strip = Array.isArray(snap.uptime_strip) && snap.uptime_strip.length ? snap.uptime_strip.slice(-24).map(normalizeStatus) : Array(24).fill('unknown')
  const knownSlots = strip.filter(s => s !== 'unknown').length
  const uptimePct = knownSlots ? `${((100 * strip.filter(s => s === 'healthy').length) / knownSlots).toFixed(1)}%` : '—'

  return jsxs('div', {
    className: 'hh-root', 'data-slot': 'health-dashboard-pane', 'data-health-version': VERSION,
    children: [
      jsxs('div', {
        className: 'hh-wrap',
        children: [
          jsxs('header', {
            className: 'hh-topbar',
            children: [
              jsxs('div', { className: 'hh-brand', children: [
                jsx('div', { className: 'hh-brand-ico', children: jsxs('svg', {
                  width: 18, height: 18, viewBox: '0 0 20 20', fill: 'none', 'aria-hidden': true,
                  children: [
                    jsx('rect', { x: 2, y: 10, width: 3, height: 7, rx: 1, fill: 'var(--hh-ok)' }),
                    jsx('rect', { x: 6.5, y: 6, width: 3, height: 11, rx: 1, fill: 'var(--hh-ok)' }),
                    jsx('rect', { x: 11, y: 3, width: 3, height: 14, rx: 1, fill: STATUS_COLOR[status] }),
                    jsx('rect', { x: 15.5, y: 8, width: 2.5, height: 9, rx: 1, fill: 'var(--muted-foreground)', opacity: 0.65 })
                  ]
                }) }),
                jsxs('div', { children: [
                  jsx('h1', { className: 'hh-brand-title', children: 'Hermes Fleet Health' }),
                  jsxs('div', { className: 'hh-subrow hh-mono', children: [
                    jsx('span', { children: store.conn() || 'hermes-hub' }), jsx('span', { children: '·' }),
                    jsx('span', { 'data-slot': 'health-freshness', children: snapshotFreshness(snapshot, error, win, lastSyncAt) }), jsx('span', { children: '·' }),
                    jsx('span', { children: lastSyncAt ? `synced ${formatAge(lastSyncAt)} ago` : 'syncing…' })
                  ] })
                ] })
              ] }),
              jsxs('div', { className: 'hh-controls', children: [
                jsxs('div', { className: 'hh-seg hh-mono', role: 'group', 'aria-label': 'Time Window', children: WINDOWS.map(w =>
                  jsx('button', { type: 'button', 'aria-pressed': win === w, onClick: () => store.refresh(w), children: w.toUpperCase() }, w)
                ) }),
                jsx('button', { type: 'button', className: 'hh-btn', 'aria-pressed': unhealthyOnly, onClick: () => store.setUnhealthyOnly(!unhealthyOnly), children: unhealthyOnly ? 'Unhealthy Only: ON' : 'Unhealthy Only' }),
                jsx('button', { type: 'button', className: 'hh-btn', onClick: () => store.setExpanded(allExpanded
                  ? expanded.filter(key => !visibleKeySet.has(key)) : [...visibleKeys, ...expanded]),
                  children: allExpanded ? 'Collapse All' : 'Expand All' }),
                jsx('button', { type: 'button', className: 'hh-btn hh-mono', onClick: () => store.refresh(win), disabled: loading, children: loading ? 'Refreshing…' : '↻ Refresh' }),
                jsx('button', { type: 'button', className: 'hh-btn hh-mono', onClick: () => store.$drawer.set({ mode: 'api', compact: true }), children: '{ } Agent JSON' }),
                onClose ? jsx('button', { type: 'button', className: 'hh-btn hh-mono', 'data-slot': 'health-close-btn', title: 'Collapse Fleet Health (or click the Health titlebar pill again)', onClick: onClose, children: '✕ Close' }) : null
              ] })
            ]
          }),

          error && consecutiveFailures === 1 && snapshot && snapshot.sources?.proxy?.ok !== false ? jsxs('div', {
            className: 'hh-panel hh-warn-bar', role: 'alert', 'data-slot': 'health-transient-warning',
            children: [
              jsxs('span', { children: [jsx('strong', { style: { color: 'var(--hh-warn)', marginRight: 6 }, children: 'Poll warning:' }), `Last refresh failed (${error}). Showing cached snapshot; will switch to offline on next failure.`] }),
              jsx('button', { type: 'button', className: 'hh-btn hh-mono', onClick: () => store.refresh(win), children: 'Retry now' })
            ]
          }) : null,

          jsxs('section', {
            className: 'hh-verdict', 'data-status': status,
            children: [
              jsxs('div', { className: 'hh-verdict-left', children: [
                jsx('div', { className: 'hh-verdict-badge hh-mono', title: 'Average domain health score (not severity)', style: { color: scoreColor(snapshot?.score) }, children: validScore(snapshot?.score) ? snapshot.score : '—' }),
                jsxs('div', { style: { minWidth: 0 }, children: [
                  jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }, children: [
                    jsx('span', { className: 'hh-pill hh-mono', 'data-tone': status, children: status.toUpperCase() }),
                    jsx('span', { className: 'hh-mono', style: { fontWeight: 600 }, children: `Score ${validScore(snapshot?.score) ? snapshot.score : '—'} / 100` }),
                    jsx('span', { className: 'hh-mono', style: { fontSize: 11.5, color: 'var(--muted-foreground)' }, children: `${critCount} critical incidents · ${warnCount} warnings · ${allDomainCount} domains` })
                  ] }),
                  disclosure('Score details', scoreOpen, () => store.toggleExpanded('panel:score')),
                  jsx('div', { 'data-slot': 'health-score-explanation', style: { marginTop: 5, fontSize: 11.5, color: 'var(--muted-foreground)' }, children: 'Score averages domain health; severity follows the worst domain.' }),
                  criticalReasons.length > 0 ? jsx('div', { 'data-slot': 'health-critical-reasons', style: { marginTop: 5, fontSize: 12, color: 'var(--hh-crit)' }, children: `${critCount} critical incidents · ${criticalDomains.length} critical domains: ${criticalReasons.join(' · ')}` }) : null,
                  jsx('div', { style: { marginTop: 5, fontSize: 12.5, color: 'var(--foreground)' }, children: allIncidents.length
                    ? `Top incident: ${allIncidents[0].title || allIncidents[0].component || 'Unnamed incident'}`
                    : status === 'healthy' ? 'All monitored domains and telemetry sources are operating within healthy thresholds.'
                    : `Fleet severity is ${status}; inspect domain checks for details.` })
                ] })
              ] }),
              scoreOpen ? jsxs('div', { className: 'hh-uptime-box', children: [
                jsxs('div', { className: 'hh-mono', style: { display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--muted-foreground)' }, children: [
                  jsx('span', { children: `${(WINDOWS.includes(snap.window) ? snap.window : win).toUpperCase()} Fleet Heartbeat` }),
                  jsx('span', { style: { color: 'var(--foreground)', fontWeight: 600 }, children: `${uptimePct} healthy` })
                ] }),
                jsx('div', {
                  className: 'hh-uptime-strip', onMouseLeave: () => setUptimeHover(null),
                  children: strip.map((st, idx) => jsx('span', {
                    className: 'hh-uptime-bar', style: { background: STATUS_COLOR[st], opacity: st === 'unknown' ? 0.35 : 0.9 },
                    onMouseEnter: () => setUptimeHover({ idx, st }), title: `Bucket ${idx + 1}/24: ${st}`
                  }, idx))
                }),
                jsx('div', { className: 'hh-mono', style: { fontSize: 10.5, color: 'var(--muted-foreground)', height: 14 }, children: uptimeHover ? `Slot ${uptimeHover.idx + 1}/24 · ${uptimeHover.st.toUpperCase()}` : 'Hover segment to inspect heartbeat' }),
                scoreTrend(snap)
              ] }) : null
            ]
          }),

          jsx(TokenAttritionPanel, { attrition: snap.token_attrition, window: win, expanded, toggleExpanded: store.toggleExpanded }),

          jsx('section', {
            className: 'hh-lenses', 'aria-label': 'Triage Lenses',
            children: LENS_META.map(meta => {
              const lensData = snap.lenses?.[meta.id] || snap.lenses?.[meta.aliases[1]] || {}
              const matching = allIncidents.filter(i => normalizeLens(i.lens) === meta.id)
              const lStatus = normalizeStatus(lensData.status || (matching.some(i => normalizeStatus(i.severity) === 'critical') ? 'critical' : matching.length ? 'degraded' : 'healthy'))
              const active = lensFilter === meta.id
              const items = Array.isArray(lensData.items) && lensData.items.length ? lensData.items : matching.slice(0, 3).map(i => i.component || i.title)
              return jsxs('button', {
                type: 'button', className: 'hh-lens-card', 'data-status': lStatus, 'data-active': active ? 'true' : 'false', 'aria-pressed': active,
                onClick: () => store.setLens(active ? null : meta.id),
                children: [
                  jsxs('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }, children: [
                    jsx('strong', { style: { fontSize: 13 }, children: meta.title }),
                    jsx('span', { className: 'hh-pill hh-mono', 'data-tone': lStatus, children: `${lensData.count ?? matching.length} active` })
                  ] }),
                  jsx('div', { className: 'hh-mono', style: { fontSize: 11.5 }, children: lensData.headline || (matching.length ? `${matching.length} issue${matching.length === 1 ? '' : 's'} detected` : 'Nominal') }),
                  items.length
                    ? jsx('ul', { className: 'hh-lens-items', children: items.slice(0, 3).map((it, idx) => jsx('li', { children: `• ${it}` }, idx)) })
                    : jsx('div', { style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: 'No active signals' })
                ]
              }, meta.id)
            })
          }),

          lensFilter === 'slow' ? jsx(LatencySlaSection, { snapshot: snap }) : null,
          jsx(LaneHealthTable, { snapshot: snap, unhealthyOnly, expanded, toggleExpanded: store.toggleExpanded }),

          jsxs('section', {
            className: 'hh-panel', 'aria-label': 'Active Incidents',
            children: [
              jsxs('div', { className: 'hh-row', children: [
                disclosure('Active Incidents', incidentsOpen, () => store.toggleExpanded('panel:incidents')),
                pill(`${visibleIncidents.length} active`, critCount ? 'critical' : warnCount ? 'degraded' : 'healthy'),
                incidentsOpen && visibleIncidents.length > 15 ? jsx('button', {
                  type: 'button', className: 'hh-btn', onClick: () => store.setShowAllIncidents(!showAllIncidents),
                  children: showAllIncidents ? 'Top 15' : 'All'
                }) : null,
                lensFilter ? jsx('button', { type: 'button', className: 'hh-btn', onClick: () => store.setLens(null), children: `Lens: ${lensFilter} ×` }) : null
              ] }),
              incidentsOpen ? jsx('div', { children: displayedIncidents.length ? displayedIncidents.map(inc => {
                const key = incidentKey(inc)
                const open = expanded.includes(key)
                const sev = normalizeStatus(inc.severity)
                return jsxs('div', { className: 'hh-inline-detail', 'data-incident': inc.id, children: [
                  jsxs('div', { className: 'hh-chips', children: [
                    pill(sev === 'degraded' ? 'WARN' : sev.toUpperCase(), sev),
                    disclosure(inc.title || inc.component || 'Unnamed incident', open, () => store.toggleExpanded(key)),
                    pill(inc.lens || 'Unknown lens'),
                    jsx('span', { className: 'hh-mono', title: inc.since, children: formatAge(inc.since) })
                  ] }),
                  mitigationBadges(inc),
                  open ? jsxs('div', { className: 'hh-inline-detail', children: [
                    inc.detail ? detailText(inc.detail) : null,
                    jsx('span', { children: [inc.domain, inc.host, inc.component].filter(Boolean).join(' · ') }),
                    inc.domain ? jsx('button', { type: 'button', className: 'hh-btn', children: 'Domain checks & API',
                      onClick: () => store.$drawer.set({ mode: 'domain', domainId: inc.domain, tab: 'checks' }) }) : null
                  ] }) : null
                ] }, key)
              }) : jsx('div', { className: 'hh-row', children: 'No active incidents in this view.' }) }) : null
            ]
          }),

          jsxs('section', {
            'aria-label': 'Domain Telemetry',
            children: [
              jsx('div', { className: 'hh-row', children: jsx('strong', { children: `Domains · ${domains.length}/${allDomainCount}` }) }),
              jsx('div', { className: 'hh-grid', children: domains.map(dom => {
                const key = `domain:${dom.id}`
                const open = expanded.includes(key)
                const tone = normalizeStatus(dom.status)
                const checks = list(dom.checks).filter(Boolean)
                const domainIncidents = allIncidents.filter(inc => inc.domain === dom.id)
                const ownerIncident = domainIncidents.find(inc => textField(inc.mitigation?.owner)) || domainIncidents[0]
                return jsxs('article', { className: 'hh-panel', 'data-domain': dom.id, 'data-status': tone, children: [
                  jsxs('div', { className: 'hh-row', children: [
                    disclosure(dom.name || dom.id, open, () => store.toggleExpanded(key)),
                    pill(tone, tone),
                    jsx('span', { className: 'hh-mono', style: { color: scoreColor(dom.score) },
                      children: validScore(dom.score) ? `${dom.score}/100` : '—' }),
                    jsx('span', { children: [dom.headline?.label, dom.headline?.value].filter(v => v != null).join(' · ') })
                  ] }),
                  ownerIncident ? jsx('div', { className: 'hh-row', children: mitigationBadges(ownerIncident) }) : null,
                  open ? jsxs('div', { className: 'hh-inline-detail', children: [
                    dom.headline?.delta ? jsx('span', { children: dom.headline.delta }) : null,
                    jsx(Sparkline, { sparkline: dom.sparkline, status: tone }),
                    jsx('div', { className: 'hh-chips', children: list(dom.sub_chips).filter(Boolean).map((chip, index) =>
                      jsx('span', { className: 'hh-chip', 'data-tone': chip.tone, children: [chip.label, chip.value].filter(v => v != null).join(' · ') }, index)) }),
                    jsx(LatencySlaTable, { domain: dom }),
                    ...checks.map((check, index) => jsxs('div', { className: 'hh-check', children: [
                      jsxs('div', { className: 'hh-chips', children: [
                        pill(normalizeStatus(check.status), normalizeStatus(check.status)),
                        jsx('strong', { children: check.name }),
                        jsx('span', { children: str(check.value) })
                      ] }),
                      check.detail ? detailText(check.detail) : null
                    ] }, index)),
                    jsx('button', { type: 'button', className: 'hh-btn', children: 'Checks, PromQL & API',
                      onClick: () => store.$drawer.set({ mode: 'domain', domainId: dom.id, tab: 'checks' }) })
                  ] }) : jsx(DomainSummary, { checks, sparkline: dom.sparkline, tone })
                ] }, key)
              }) }),
              !domains.length ? jsx('div', { className: 'hh-row', children: allDomainCount ? 'No unhealthy domains.' : 'Domain telemetry unavailable.' }) : null
            ]
          })
        ]
      }),
      jsx(DetailDrawer, { store, snapshot: snap, win })
    ]
  })
}

export function titlebarTool(store, paneCtrl = null) {
  return {
    id: ID, label: 'Hermes Fleet Health', title: 'Hermes Fleet Health — click to toggle dashboard',
    span: TITLEBAR_SPAN, className: 'hh-tool', icon: jsx(TitlebarChip, { store }),
    onSelect: () => { if (toggleHealthPane(host, paneCtrl)) store.refresh() }
  }
}

export default {
  id: ID, name: 'Hermes Fleet Health', version: VERSION,
  description: 'Titlebar health chip and Precision Telemetry Control Room dashboard pane for the Hermes fleet.',
  register(ctx) {
    syncHealthStyle(true)
    ctx.onDispose?.(() => syncHealthStyle(false))
    const store = createStore(ctx)
    store.refresh()
    ctx.setInterval?.(() => { if (!isHidden()) store.refresh() }, POLL_MS)
    if (typeof document !== 'undefined' && document.addEventListener) {
      const onVis = () => { if (!isHidden()) store.refresh() }
      document.addEventListener('visibilitychange', onVis)
      ctx.onDispose?.(() => document.removeEventListener('visibilitychange', onVis))
    }
    let disposePane = null
    const isPaneOpen = () => {
      if (!disposePane) return false
      try {
        const vis = typeof host?.paneVisibility === 'function' ? host.paneVisibility(HEALTH_PANE_ID)?.get?.() : undefined
        if (vis === false) return false
      } catch {}
      return true
    }
    const closePane = () => {
      if (!disposePane) return false
      const d = disposePane
      disposePane = null
      try { d() } catch {}
      return true
    }
    const openPane = () => {
      if (!disposePane) {
        disposePane = ctx.register({
          id: 'health-dashboard', area: PANES_AREA, title: 'Hermes Fleet Health',
          data: {
            id: HEALTH_PANE_ID, title: 'Hermes Fleet Health', tabTitle: () => 'Fleet Health',
            tabTitleText: () => 'Fleet Health', icon: 'activity', placement: 'main',
            defaultVisible: false, collapsible: true, hideOnly: true
          },
          render: () => jsx(HealthDashboardPane, { store, onClose: closePane })
        }) || (() => {})
      }
      host?.undismissPane?.(HEALTH_PANE_ID)
      host?.revealPane?.(HEALTH_PANE_ID)
      return true
    }
    const paneCtrl = {
      isOpen: isPaneOpen,
      open: openPane,
      close: closePane,
      toggle: () => (isPaneOpen() ? (closePane(), false) : openPane())
    }
    ctx.onDispose?.(() => closePane())
    ctx.register({ id: 'health-titlebar-chip', area: TITLEBAR_AREA, order: TITLEBAR_ORDER, data: titlebarTool(store, paneCtrl) })
    const toggleHealth = () => { if (paneCtrl.toggle()) store.refresh() }
    ctx.register({
      id: 'show-health-dashboard', area: PALETTE_AREA,
      data: {
        id: 'health.showDashboard', action: 'health.showDashboard',
        title: 'Toggle Hermes Fleet Health', label: 'Toggle Hermes Fleet Health',
        keywords: ['health', 'fleet', 'telemetry', 'incidents', 'status', 'sparkline'],
        handler: toggleHealth, onSelect: toggleHealth, run: toggleHealth
      }
    })
  }
}
