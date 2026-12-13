/**
 * Hermes Fleet Health — Precision Telemetry Control Room Desktop Plugin (`desktop-plugins/health`):
 * - Titlebar chip (`titleBar.tools.right`, order 58, span 5): beacon dot, 12-slot uptime strip, compact readout.
 * - Full Fleet Health Dashboard pane (`health:health-dashboard`, `area: 'panes'`, `placement: 'main'`, no `dock.enforce`).
 * - Command Palette entry (`health.showDashboard`, "Show Hermes Fleet Health").
 * Self-contained single-file ES module (no relative imports). Polls `/api/plugins/health/snapshot` on `hermes-hub` every 15s.
 */

import { atom, host, useValue } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'health'
// Preserve the registered contribution ID used by existing persisted layouts.
// ctx.register namespaces the local id; data.id does not override that identity.
export const HEALTH_PANE_ID = 'health:health-dashboard'
export const VERSION = '1.1.1'
export const PANES_AREA = sdk.PANES_AREA || 'panes'
export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'
export const TITLEBAR_AREA = 'titleBar.tools.right'
export const TITLEBAR_ORDER = 58
export const TITLEBAR_SPAN = 5
export const POLL_MS = 15_000
export const WINDOWS = ['1h', '24h', '7d']
export const STYLE_ATTR = 'data-hermes-health-style'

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

const LENS_META = [
  { id: 'crashes', aliases: ['crashes', 'crash'], title: 'Crashes & Restarts' },
  { id: 'stuck', aliases: ['stuck', 'stalled'], title: 'Stuck & Stalled' },
  { id: 'slow', aliases: ['slow', 'saturated'], title: 'Slow & Saturated' }
]

const STATUS_RANK = { unknown: 0, healthy: 1, degraded: 2, critical: 3 }
const STATUS_COLOR = {
  healthy: 'var(--hh-ok)',
  degraded: 'var(--hh-warn)',
  critical: 'var(--hh-crit)',
  unknown: 'var(--hh-unk)'
}

const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
const isHidden = () => typeof document !== 'undefined' && !!document.hidden

export const HEALTH_CSS = [
  `.hh-tool{width:max-content!important;min-width:calc(${TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:240px!important;padding:0 6px!important}`,
  `.hh-tool:empty{display:none!important}`,
  `.hh-root,.hh-tb{--hh-ok:var(--success,#3fb950);--hh-warn:var(--warning,#e3b341);--hh-crit:var(--error,#f85149);--hh-unk:color-mix(in srgb,var(--muted-foreground,#8b949e) 42%,transparent)}`,
  `.hh-tb{display:inline-flex;align-items:center;gap:6px;height:100%;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap;user-select:none;color:var(--foreground);cursor:pointer}`,
  `.hh-dot{width:7px;height:7px;border-radius:999px;flex:0 0 auto;display:inline-block}`,
  `.hh-mini-strip{display:inline-flex;gap:1px;align-items:center;height:9px}`,
  `.hh-mini-strip i{width:2.5px;height:9px;border-radius:1px;opacity:.9;display:block}`,
  `.hh-tb-lbl{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:10.5px}`,
  `.hh-root{height:100%;overflow-y:auto;background:var(--background);color:var(--foreground);font-size:13px;position:relative;-webkit-user-select:text;user-select:text}`,
  `.hh-root button{-webkit-user-select:none;user-select:none}`,
  `.hh-wrap{max-width:1440px;margin:0 auto;padding:16px 20px 28px;display:flex;flex-direction:column;gap:16px}`,
  `.hh-mono{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-variant-numeric:tabular-nums}`,
  `.hh-topbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding-bottom:12px;border-bottom:1px solid var(--border)}`,
  `.hh-brand{display:flex;align-items:center;gap:10px;min-width:0}`,
  `.hh-brand-ico{width:34px;height:34px;border-radius:8px;border:1px solid var(--border);background:var(--card);display:flex;align-items:center;justify-content:center;flex:0 0 auto}`,
  `.hh-brand-title{font-size:15px;font-weight:600;letter-spacing:-0.01em;margin:0}`,
  `.hh-subrow{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;color:var(--muted-foreground);margin-top:2px}`,
  `.hh-controls{display:flex;flex-wrap:wrap;align-items:center;gap:8px}`,
  `.hh-seg{display:inline-flex;border:1px solid var(--border);border-radius:7px;background:var(--sidebar,var(--card));padding:2px;gap:2px}`,
  `.hh-seg button{border:0;background:transparent;color:var(--muted-foreground);padding:3px 9px;border-radius:5px;font-size:11px;font-weight:500;cursor:pointer}`,
  `.hh-seg button[aria-pressed="true"]{background:var(--card);color:var(--foreground);box-shadow:0 1px 2px rgba(0,0,0,0.18)}`,
  `.hh-btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--border);background:var(--card);color:var(--foreground);border-radius:7px;padding:5px 10px;font-size:11.5px;font-weight:500;cursor:pointer}`,
  `.hh-btn:hover{background:var(--accent,color-mix(in srgb,var(--foreground) 7%,var(--card)))}`,
  `.hh-btn[aria-pressed="true"]{border-color:var(--primary,var(--hh-ok));background:color-mix(in srgb,var(--primary,var(--hh-ok)) 14%,var(--card))}`,
  `.hh-verdict{border:1px solid var(--border);border-radius:12px;background-color:var(--card);background-image:linear-gradient(to right,color-mix(in srgb,var(--border) 35%,transparent) 1px,transparent 1px),linear-gradient(to bottom,color-mix(in srgb,var(--border) 35%,transparent) 1px,transparent 1px);background-size:28px 28px;padding:16px 18px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px}`,
  `.hh-verdict[data-status="critical"]{border-color:color-mix(in srgb,var(--hh-crit) 48%,var(--border));background-color:color-mix(in srgb,var(--hh-crit) 8%,var(--card))}`,
  `.hh-verdict[data-status="degraded"]{border-color:color-mix(in srgb,var(--hh-warn) 46%,var(--border));background-color:color-mix(in srgb,var(--hh-warn) 7%,var(--card))}`,
  `.hh-verdict[data-status="healthy"]{border-color:color-mix(in srgb,var(--hh-ok) 36%,var(--border));background-color:color-mix(in srgb,var(--hh-ok) 5%,var(--card))}`,
  `.hh-verdict-left{display:flex;align-items:center;gap:14px;min-width:0;flex:1 1 320px}`,
  `.hh-verdict-badge{width:44px;height:44px;border-radius:10px;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:15px;flex:0 0 auto;border:1px solid var(--border)}`,
  `.hh-pill{display:inline-flex;align-items:center;gap:5px;border-radius:5px;padding:2px 7px;font-size:10.5px;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;white-space:nowrap}`,
  `.hh-pill[data-tone="healthy"],.hh-pill[data-tone="ok"]{background:color-mix(in srgb,var(--hh-ok) 15%,transparent);color:var(--hh-ok);border:1px solid color-mix(in srgb,var(--hh-ok) 36%,transparent)}`,
  `.hh-pill[data-tone="degraded"],.hh-pill[data-tone="warn"]{background:color-mix(in srgb,var(--hh-warn) 16%,transparent);color:var(--hh-warn);border:1px solid color-mix(in srgb,var(--hh-warn) 38%,transparent)}`,
  `.hh-pill[data-tone="critical"],.hh-pill[data-tone="crit"]{background:color-mix(in srgb,var(--hh-crit) 16%,transparent);color:var(--hh-crit);border:1px solid color-mix(in srgb,var(--hh-crit) 40%,transparent)}`,
  `.hh-pill[data-tone="unknown"],.hh-pill[data-tone="neutral"]{background:color-mix(in srgb,var(--muted-foreground) 12%,transparent);color:var(--muted-foreground);border:1px solid color-mix(in srgb,var(--border) 80%,transparent)}`,
  `.hh-uptime-box{min-width:230px;flex:0 0 auto}`,
  `.hh-uptime-strip{display:grid;grid-template-columns:repeat(24,minmax(0,1fr));gap:3px;height:18px;align-items:end;margin:5px 0 3px}`,
  `.hh-uptime-bar{border-radius:2px;height:100%;cursor:pointer;transition:transform 100ms ease,opacity 100ms ease}`,
  `.hh-uptime-bar:hover{transform:scaleY(1.18);opacity:1}`,
  `.hh-lenses{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}`,
  `@media (max-width:760px){.hh-lenses{grid-template-columns:1fr}}`,
  `.hh-lens-card{text-align:left;border:1px solid var(--border);border-radius:10px;background:var(--card);padding:12px 14px;cursor:pointer;display:flex;flex-direction:column;gap:6px;transition:border-color 140ms ease,transform 140ms ease}`,
  `.hh-lens-card:hover{border-color:color-mix(in srgb,var(--foreground) 30%,var(--border));transform:translateY(-1px)}`,
  `.hh-lens-card[data-active="true"]{border-color:var(--primary,var(--hh-ok));box-shadow:0 0 0 1px color-mix(in srgb,var(--primary,var(--hh-ok)) 45%,transparent)}`,
  `.hh-lens-card[data-status="critical"]{border-left:3px solid var(--hh-crit)}.hh-lens-card[data-status="degraded"]{border-left:3px solid var(--hh-warn)}.hh-lens-card[data-status="healthy"]{border-left:3px solid var(--hh-ok)}`,
  `.hh-lens-items{margin:2px 0 0;padding:0;list-style:none;display:flex;flex-direction:column;gap:3px;font-size:11.5px;color:var(--muted-foreground)}`,
  `.hh-lens-items li{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
  `.hh-panel{border:1px solid var(--border);border-radius:11px;background:var(--card);overflow:hidden}`,
  `.hh-lane-scroll{overflow-x:auto}.hh-lane-table{width:100%;border-collapse:collapse;font-size:11.5px;white-space:nowrap;text-align:right}`,
  `.hh-lane-table th,.hh-lane-table td{padding:7px 12px;border-bottom:1px solid var(--border)}.hh-lane-table th:first-child,.hh-lane-table td:nth-child(2),.hh-lane-table th:nth-child(2),.hh-lane-table th:last-child,.hh-lane-table td:last-child{text-align:left}`,
  `.hh-lane-table thead{color:var(--muted-foreground)}.hh-lane-table tbody tr:last-child>*{border-bottom:0}.hh-lane-table tbody tr:hover{background:color-mix(in srgb,var(--foreground) 4%,transparent)}`,
  `.hh-panel-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border);background:color-mix(in srgb,var(--sidebar,var(--card)) 60%,var(--card))}`,
  `.hh-inc-row{width:100%;text-align:left;border:0;border-bottom:1px solid var(--border);background:transparent;color:var(--foreground);padding:10px 14px;display:grid;grid-template-columns:auto 1fr auto;gap:4px 12px;align-items:start;cursor:pointer}`,
  `.hh-inc-row:last-child{border-bottom:0}.hh-inc-row:hover{background:color-mix(in srgb,var(--foreground) 4%,transparent)}`,
  `.hh-inc-row[data-sev="critical"]{border-left:3px solid var(--hh-crit)}.hh-inc-row[data-sev="degraded"]{border-left:3px solid var(--hh-warn)}.hh-inc-row[data-sev="unknown"]{border-left:3px solid var(--muted-foreground)}`,
  `.hh-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(285px,1fr));gap:12px}`,
  `.hh-domain-card{text-align:left;border:1px solid var(--border);border-radius:11px;background:var(--card);padding:13px 14px;display:flex;flex-direction:column;gap:9px;cursor:pointer;transition:border-color 140ms ease,transform 140ms ease}`,
  `.hh-domain-card:hover{border-color:color-mix(in srgb,var(--foreground) 32%,var(--border));transform:translateY(-1px)}`,
  `.hh-domain-card[data-status="critical"]{border-left:3px solid var(--hh-crit)}.hh-domain-card[data-status="degraded"]{border-left:3px solid var(--hh-warn)}.hh-domain-card[data-status="healthy"]{border-left:3px solid var(--hh-ok)}`,
  `.hh-kpi-row{display:flex;align-items:baseline;justify-content:space-between;gap:8px}`,
  `.hh-kpi-val{font-size:20px;font-weight:700;letter-spacing:-0.02em}`,
  `.hh-chips{display:flex;flex-wrap:wrap;gap:5px}`,
  `.hh-chip{font-size:10.5px;border-radius:5px;padding:2px 6px;border:1px solid var(--border);color:var(--muted-foreground);background:color-mix(in srgb,var(--muted-foreground) 8%,transparent)}`,
  `.hh-chip[data-tone="crit"]{color:var(--hh-crit);border-color:color-mix(in srgb,var(--hh-crit) 36%,transparent);background:color-mix(in srgb,var(--hh-crit) 12%,transparent)}`,
  `.hh-chip[data-tone="warn"]{color:var(--hh-warn);border-color:color-mix(in srgb,var(--hh-warn) 36%,transparent);background:color-mix(in srgb,var(--hh-warn) 12%,transparent)}`,
  `.hh-chip[data-tone="ok"]{color:var(--hh-ok);border-color:color-mix(in srgb,var(--hh-ok) 32%,transparent);background:color-mix(in srgb,var(--hh-ok) 10%,transparent)}`,
  `.hh-drawer-backdrop{position:fixed;inset:0;z-index:60;background:color-mix(in srgb,var(--background) 62%,transparent);backdrop-filter:blur(3px);display:flex;justify-content:flex-end}`,
  `.hh-drawer{width:min(620px,94vw);height:100%;background:var(--card);border-left:1px solid var(--border);box-shadow:-12px 0 36px rgba(0,0,0,0.32);display:flex;flex-direction:column}`,
  `.hh-drawer-hd{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--border);background:color-mix(in srgb,var(--sidebar,var(--card)) 65%,var(--card))}`,
  `.hh-drawer-tabs{display:flex;gap:4px;padding:6px 18px 0;border-bottom:1px solid var(--border)}`,
  `.hh-drawer-tabs button{border:0;border-bottom:2px solid transparent;background:transparent;color:var(--muted-foreground);padding:6px 10px;font-size:12px;font-weight:500;cursor:pointer}`,
  `.hh-drawer-tabs button[aria-selected="true"]{border-bottom-color:var(--primary,var(--hh-ok));color:var(--foreground)}`,
  `.hh-drawer-body{flex:1;overflow-y:auto;padding:16px 18px;display:flex;flex-direction:column;gap:12px}`,
  `.hh-code{background:var(--background);border:1px solid var(--border);border-radius:8px;padding:10px 12px;font-size:11.5px;overflow-x:auto;white-space:pre-wrap;word-break:break-word;margin:0}`,
  `.hh-check{border:1px solid var(--border);border-radius:8px;padding:10px 12px;background:var(--background);display:flex;flex-direction:column;gap:5px}`,
  `.hh-warn-bar{padding:10px 14px;border-color:color-mix(in srgb,var(--hh-warn) 48%,var(--border));background:color-mix(in srgb,var(--hh-warn) 10%,var(--card));display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px}`
].join('')

// ── pure helpers (exported for tests) ─────────────────────────────────────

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
  return incidents.slice().sort((a, b) => {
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

export function orderedDomains(snapshot, { unhealthyOnly = false } = {}) {
  const map = snapshot?.domains && typeof snapshot.domains === 'object' ? snapshot.domains : {}
  const keys = [...CANONICAL_DOMAIN_ORDER.filter(k => map[k]), ...Object.keys(map).filter(k => !CANONICAL_DOMAIN_ORDER.includes(k))]
  const list = keys.map(k => ({ id: k, ...map[k] }))
  return unhealthyOnly ? list.filter(d => normalizeStatus(d.status) !== 'healthy') : list
}

// Unknown telemetry sorts ahead of healthy, but below confirmed degradation.
const LANE_RANK = { healthy: 0, unknown: 1, degraded: 2, critical: 3 }
const mqTone = queue => str(queue?.status).toLowerCase() === 'idle' ? 'healthy' : normalizeStatus(queue?.status)
const laneRank = lane => Math.max(LANE_RANK[normalizeStatus(lane.status)], LANE_RANK[mqTone(lane.merge_queue)])
const laneCount = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? String(value) : '—'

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

export function LaneHealthTable({ snapshot, unhealthyOnly = false }) {
  const lanes = orderedLanes(snapshot, { unhealthyOnly })
  const columns = ['Lane', 'Status', 'Run/max', 'Ready', 'Blocked', 'Asks', 'MQ depth', 'Oldest MQ age', 'MQ status']
  return jsxs('section', {
    className: 'hh-panel', 'aria-label': 'Lane & Merge Queue Health', 'data-slot': 'health-lanes',
    children: [
      jsxs('div', { className: 'hh-panel-hd', children: [
        jsx('strong', { children: 'Lane & Merge Queue Health' }),
        jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: `${lanes.length} lanes · unhealthy first` })
      ] }),
      lanes.length ? jsx('div', { className: 'hh-lane-scroll', children: jsxs('table', {
        className: 'hh-lane-table hh-mono', 'aria-label': 'Lane & Merge Queue Health',
        children: [
          jsx('thead', { children: jsx('tr', { children: columns.map(label => jsx('th', { scope: 'col', children: label }, label)) }) }),
          jsx('tbody', { children: lanes.map(lane => {
            const queue = lane.merge_queue
            const status = normalizeStatus(lane.status)
            const queueStatus = mqTone(queue)
            return jsxs('tr', { 'data-lane': lane.lane, children: [
              jsx('th', { scope: 'row', title: str(lane.detail), children: lane.lane }),
              jsx('td', { title: str(lane.detail), children: jsx('span', { className: 'hh-pill', 'data-tone': status, children: status.toUpperCase() }) }),
              jsx('td', { children: `${laneCount(lane.running)}/${laneCount(lane.max_concurrency)}` }),
              jsx('td', { children: laneCount(lane.ready) }),
              jsx('td', { children: laneCount(lane.blocked) }),
              jsx('td', { children: laneCount(lane.open_asks) }),
              jsx('td', { children: laneCount(queue?.depth) }),
              jsx('td', { children: formatQueueAge(queue?.oldest_age_seconds) }),
              jsx('td', { title: str(queue?.detail), children: jsx('span', {
                className: 'hh-pill', 'data-tone': queueStatus,
                children: (str(queue?.status).toLowerCase() === 'idle' ? 'idle' : queueStatus).toUpperCase()
              }) })
            ] }, lane.lane)
          }) })
        ]
      }) }) : jsx('div', { style: { padding: '12px 14px', color: 'var(--muted-foreground)' },
        children: orderedLanes(snapshot).length ? 'No unhealthy lanes.' : 'Lane telemetry unavailable.' })
    ]
  })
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

export function syncHealthStyle(enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const existing = typeof head.querySelector === 'function' ? head.querySelector(`style[${STYLE_ATTR}="true"]`) : null
  if (!enabled) { existing?.remove?.(); return null }
  if (existing) { existing.textContent = HEALTH_CSS; return existing }
  const el = document.createElement('style')
  el.setAttribute?.(STYLE_ATTR, 'true')
  el.textContent = HEALTH_CSS
  head.appendChild?.(el)
  return el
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
  const $window = atom('24h')
  const $snapshot = atom(null)
  const $error = atom(null)
  const $consecutiveFailures = atom(0)
  const $loading = atom(false)
  const $lastSyncAt = atom(0)
  const $lensFilter = atom(null)
  const $unhealthyOnly = atom(false)
  const $drawer = atom(null)
  let inflight = null
  let consecutiveFailures = 0

  const conn = () => { try { return pickHubConnectionId(host.state?.gateways?.get?.()) } catch { return null } }

  const refresh = winOverride => {
    const win = WINDOWS.includes(winOverride) ? winOverride : $window.get()
    if (winOverride && WINDOWS.includes(winOverride) && winOverride !== $window.get()) $window.set(winOverride)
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

  return { $window, $snapshot, $error, $consecutiveFailures, $loading, $lastSyncAt, $lensFilter, $unhealthyOnly, $drawer, conn, refresh }
}

// ── UI components ─────────────────────────────────────────────────────────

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

function CopyButton({ text, label = 'Copy' }) {
  const [copied, setCopied] = useState(false)
  return jsx('button', {
    type: 'button', className: 'hh-btn hh-mono', style: { padding: '2px 8px', fontSize: 10.5 },
    onClick: e => {
      e.stopPropagation()
      try { globalThis.navigator?.clipboard?.writeText?.(text); setCopied(true); setTimeout(() => setCopied(false), 1400) } catch {}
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
                          chk.detail ? jsx('div', { style: { fontSize: 12, color: 'var(--muted-foreground)' }, children: chk.detail }) : null,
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
  const [incCollapsed, setIncCollapsed] = useState(false)
  const [uptimeHover, setUptimeHover] = useState(null)

  useEffect(() => {
    store.refresh()
    if (typeof window === 'undefined' || !window.addEventListener) return
    const onKey = e => { if (e.key === 'Escape') store.$drawer.set(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [store])

  const snap = snapshot || buildFallbackSnapshot('Waiting for initial telemetry snapshot…', win)
  const status = normalizeStatus(snap.status)
  const allIncidents = sortIncidents(snap.incidents)
  const visibleIncidents = lensFilter ? allIncidents.filter(i => normalizeLens(i.lens) === lensFilter) : allIncidents
  const critCount = allIncidents.filter(i => normalizeStatus(i.severity) === 'critical').length
  const warnCount = allIncidents.filter(i => normalizeStatus(i.severity) === 'degraded').length
  const criticalDomains = orderedDomains(snap).filter(d => normalizeStatus(d.status) === 'critical')
  const criticalReasons = allIncidents.filter(i => normalizeStatus(i.severity) === 'critical').map(i => i.component || i.title || 'Unnamed incident')
  if (!criticalReasons.length) {
    for (const dom of criticalDomains) {
      const checks = (Array.isArray(dom.checks) ? dom.checks : []).filter(c => normalizeStatus(c.status) === 'critical')
      criticalReasons.push(`${dom.name || dom.id}${checks.length ? `: ${checks.map(c => c.name || 'Unnamed check').join(', ')}` : ''}`)
    }
  }
  const domains = orderedDomains(snap, { unhealthyOnly })
  const allDomainCount = orderedDomains(snap, { unhealthyOnly: false }).length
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
                    jsx('span', { children: `cache ${snap.cache_age_ms ?? 0}ms` }), jsx('span', { children: '·' }),
                    jsx('span', { children: lastSyncAt ? `synced ${formatAge(lastSyncAt)} ago` : 'syncing…' })
                  ] })
                ] })
              ] }),
              jsxs('div', { className: 'hh-controls', children: [
                jsxs('div', { className: 'hh-seg hh-mono', role: 'group', 'aria-label': 'Time Window', children: WINDOWS.map(w =>
                  jsx('button', { type: 'button', 'aria-pressed': win === w, onClick: () => store.refresh(w), children: w.toUpperCase() }, w)
                ) }),
                jsx('button', { type: 'button', className: 'hh-btn', 'aria-pressed': unhealthyOnly, onClick: () => store.$unhealthyOnly.set(!unhealthyOnly), children: unhealthyOnly ? 'Unhealthy Only: ON' : 'Unhealthy Only' }),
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
                jsx('div', { className: 'hh-verdict-badge hh-mono', title: 'Average domain health score (not severity)', style: { color: 'var(--foreground)' }, children: snap.score != null ? snap.score : '—' }),
                jsxs('div', { style: { minWidth: 0 }, children: [
                  jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }, children: [
                    jsx('span', { className: 'hh-pill hh-mono', 'data-tone': status, children: status.toUpperCase() }),
                    jsx('span', { className: 'hh-mono', style: { fontWeight: 600 }, children: `Score ${snap.score ?? '—'} / 100` }),
                    jsx('span', { className: 'hh-mono', style: { fontSize: 11.5, color: 'var(--muted-foreground)' }, children: `${critCount} critical incidents · ${warnCount} warnings · ${allDomainCount} domains` })
                  ] }),
                  jsx('div', { 'data-slot': 'health-score-explanation', style: { marginTop: 5, fontSize: 11.5, color: 'var(--muted-foreground)' }, children: 'Score averages domain health; severity follows the worst domain. A high average does not clear critical alerts.' }),
                  criticalReasons.length > 0 ? jsx('div', { 'data-slot': 'health-critical-reasons', style: { marginTop: 5, fontSize: 12, color: 'var(--hh-crit)' }, children: `${critCount} critical incidents · ${criticalDomains.length} critical domains: ${criticalReasons.join(' · ')}` }) : null,
                  jsx('div', { style: { marginTop: 5, fontSize: 12.5, color: 'var(--foreground)' }, children: allIncidents.length
                    ? `${allIncidents[0].component || allIncidents[0].title}: ${allIncidents[0].detail || 'Active incident detected'}`
                    : status === 'healthy' ? 'All monitored domains and telemetry sources are operating within healthy thresholds.'
                    : `Fleet severity is ${status}; inspect domain checks for details.` })
                ] })
              ] }),
              jsxs('div', { className: 'hh-uptime-box', children: [
                jsxs('div', { className: 'hh-mono', style: { display: 'flex', justifyContent: 'space-between', fontSize: 11, color: 'var(--muted-foreground)' }, children: [
                  jsx('span', { children: `${win.toUpperCase()} Fleet Heartbeat` }),
                  jsx('span', { style: { color: 'var(--foreground)', fontWeight: 600 }, children: `${uptimePct} healthy` })
                ] }),
                jsx('div', {
                  className: 'hh-uptime-strip', onMouseLeave: () => setUptimeHover(null),
                  children: strip.map((st, idx) => jsx('span', {
                    className: 'hh-uptime-bar', style: { background: STATUS_COLOR[st], opacity: st === 'unknown' ? 0.35 : 0.9 },
                    onMouseEnter: () => setUptimeHover({ idx, st }), title: `Bucket ${idx + 1}/24: ${st}`
                  }, idx))
                }),
                jsx('div', { className: 'hh-mono', style: { fontSize: 10.5, color: 'var(--muted-foreground)', height: 14 }, children: uptimeHover ? `Slot ${uptimeHover.idx + 1}/24 · ${uptimeHover.st.toUpperCase()}` : 'Hover segment to inspect heartbeat' })
              ] })
            ]
          }),

          jsx('section', {
            className: 'hh-lenses', 'aria-label': 'Triage Lenses',
            children: LENS_META.map(meta => {
              const lensData = snap.lenses?.[meta.id] || snap.lenses?.[meta.aliases[1]] || {}
              const matching = allIncidents.filter(i => normalizeLens(i.lens) === meta.id)
              const lStatus = normalizeStatus(lensData.status || (matching.some(i => normalizeStatus(i.severity) === 'critical') ? 'critical' : matching.length ? 'degraded' : 'healthy'))
              const active = lensFilter === meta.id
              const items = Array.isArray(lensData.items) && lensData.items.length ? lensData.items : matching.slice(0, 3).map(i => i.component || i.title)
              return jsxs('button', {
                type: 'button', className: 'hh-lens-card', 'data-status': lStatus, 'data-active': active ? 'true' : 'false',
                onClick: () => store.$lensFilter.set(active ? null : meta.id),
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

          jsx(LaneHealthTable, { snapshot: snap, unhealthyOnly }),

          jsxs('section', {
            className: 'hh-panel', 'aria-label': 'Active Incidents',
            children: [
              jsxs('div', { className: 'hh-panel-hd', children: [
                jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }, children: [
                  jsx('strong', { style: { fontSize: 13 }, children: 'Active Incidents' }),
                  jsx('span', { className: 'hh-pill hh-mono', 'data-tone': critCount > 0 ? 'critical' : warnCount > 0 ? 'degraded' : 'healthy', children: `${visibleIncidents.length} active` }),
                  lensFilter ? jsx('button', { type: 'button', className: 'hh-btn hh-mono', style: { padding: '2px 7px', fontSize: 10.5 }, onClick: () => store.$lensFilter.set(null), children: `Lens: ${lensFilter} ×` }) : null
                ] }),
                jsx('button', { type: 'button', className: 'hh-btn hh-mono', style: { padding: '3px 8px', fontSize: 11 }, onClick: () => setIncCollapsed(v => !v), children: incCollapsed ? 'Expand' : 'Collapse' })
              ] }),
              !incCollapsed ? (visibleIncidents.length
                ? jsx('div', {
                    children: visibleIncidents.map((inc, idx) => {
                      const sev = normalizeStatus(inc.severity)
                      return jsxs('button', {
                        type: 'button', className: 'hh-inc-row', 'data-sev': sev,
                        onClick: () => store.$drawer.set({ mode: 'domain', domainId: inc.domain || 'telemetry-self', incidentId: inc.id, tab: 'checks' }),
                        children: [
                          jsx('span', { className: 'hh-pill hh-mono', 'data-tone': sev, children: sev === 'degraded' ? 'WARN' : sev.toUpperCase() }),
                          jsxs('div', { style: { minWidth: 0 }, children: [
                            jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }, children: [
                              jsx('strong', { style: { fontSize: 12.5 }, children: inc.component || inc.title }),
                              jsx('span', { className: 'hh-chip hh-mono', children: normalizeLens(inc.lens) }),
                              inc.host ? jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: inc.host }) : null
                            ] }),
                            jsx('div', { style: { fontSize: 12, color: 'var(--muted-foreground)', marginTop: 2 }, children: inc.detail || inc.title })
                          ] }),
                          jsxs('div', { className: 'hh-mono', style: { textAlign: 'right', fontSize: 11, color: 'var(--muted-foreground)', whiteSpace: 'nowrap' }, children: [
                            jsx('div', { children: formatAge(inc.since) }),
                            inc.repair_card_id ? jsx('div', { style: { fontSize: 10, marginTop: 2 }, children: inc.repair_card_id }) : null
                          ] })
                        ]
                      }, inc.id || idx)
                    })
                  })
                : jsx('div', { style: { padding: '14px 16px', fontSize: 12.5, color: 'var(--muted-foreground)' }, children: lensFilter ? `No active incidents in the "${lensFilter}" lens.` : 'All systems nominal — no active incidents.' })
              ) : null
            ]
          }),

          jsxs('section', {
            style: { display: 'flex', flexDirection: 'column', gap: 10 }, 'aria-label': '8-Domain Telemetry Matrix',
            children: [
              jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 8 }, children: [
                jsx('strong', { style: { fontSize: 13.5 }, children: '8-Domain Telemetry Matrix' }),
                jsx('span', { className: 'hh-mono', style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: `Showing ${domains.length} of ${allDomainCount} domains · Click any card for checks & PromQL` })
              ] }),
              domains.length
                ? jsx('div', {
                    className: 'hh-grid',
                    children: domains.map(dom => {
                      const dStatus = normalizeStatus(dom.status)
                      const checksNote = dom.total_checks ? `${dom.unhealthy_checks || 0}/${dom.total_checks} bad` : (dom.score != null ? `${dom.score}/100` : '—')
                      return jsxs('button', {
                        type: 'button', className: 'hh-domain-card', 'data-status': dStatus, 'data-domain': dom.id,
                        onClick: () => store.$drawer.set({ mode: 'domain', domainId: dom.id, tab: 'checks' }),
                        children: [
                          jsxs('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }, children: [
                            jsx('strong', { style: { fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: dom.name || dom.id }),
                            jsx('span', { className: 'hh-pill hh-mono', 'data-tone': dStatus, children: dStatus === 'degraded' ? 'WARN' : dStatus })
                          ] }),
                          jsxs('div', { className: 'hh-kpi-row', children: [
                            jsxs('div', { children: [
                              jsx('div', { style: { fontSize: 11, color: 'var(--muted-foreground)' }, children: dom.headline?.label || 'Status' }),
                              jsx('div', { className: 'hh-kpi-val hh-mono', children: dom.headline?.value ?? '—' })
                            ] }),
                            jsxs('div', { className: 'hh-mono', style: { textAlign: 'right', fontSize: 11, color: 'var(--muted-foreground)' }, children: [
                              dom.headline?.delta ? jsx('div', { style: { color: 'var(--foreground)', fontWeight: 600 }, children: dom.headline.delta }) : null,
                              jsx('div', { children: checksNote })
                            ] })
                          ] }),
                          jsx(Sparkline, { sparkline: dom.sparkline, status: dStatus }),
                          Array.isArray(dom.sub_chips) && dom.sub_chips.length
                            ? jsx('div', { className: 'hh-chips', children: dom.sub_chips.slice(0, 4).map((ch, idx) => jsx('span', { className: 'hh-chip hh-mono', 'data-tone': ch.tone || 'neutral', children: ch.label || str(ch) }, idx)) })
                            : null
                        ]
                      }, dom.id)
                    })
                  })
                : jsx('div', { className: 'hh-panel', style: { padding: 16, fontSize: 12.5, color: 'var(--muted-foreground)' }, children: 'No unhealthy domains right now.' })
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
