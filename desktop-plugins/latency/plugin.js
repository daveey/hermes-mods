// Ledger: server-owned quantiles and counts; renderer emits identifier-only spans.
import { host, useValue, useQuery, useQueryClient, STATUSBAR_AREAS, PALETTE_AREA, TRANSCRIPT_DIRECTIVE_AREA, Popover, PopoverTrigger, PopoverContent, Dialog, DialogContent, DialogTitle } from '@hermes/plugin-sdk'
import { createElement as h, createElement as grafanaElement, useState, useEffect, useRef } from 'react'

// Desktop disk plugins are single-file modules (no relative imports). All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-latency'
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


export const RANGES = ['24h', '7d', '30d', '90d']
export const UI_METRICS = ['ui.session_switch', 'ui.new_session', 'ui.card_create', 'ui.card_read', 'ui.decision_submit']
const SHOW = 'hermes-show-latency'
const SAFE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/
export const CSS = `
.hermes-latency{--lat-bg:#000;--lat-surface:#121214;--lat-line:#2c2c31;--lat-fg:#ededed;--lat-muted:#7c7c84;--lat-cyan:#7cf2ff;--lat-ok:#3ddc84;--lat-warn:#ffb020;--lat-bad:#ff4d5e;color:var(--lat-fg);background:var(--lat-bg);font:12px/1.4 Inter,-apple-system,system-ui,sans-serif;box-sizing:border-box;min-width:0}
.hermes-latency *{box-sizing:border-box}.hermes-latency button{font:inherit;color:inherit;cursor:pointer}.lat-chip{display:inline-flex;align-items:center;gap:6px;white-space:nowrap;flex:none;border:1px solid var(--lat-line);border-radius:5px;padding:2px 7px;height:24px}.lat-chip svg{width:44px;height:14px;flex:none}.lat-pop{padding:8px 10px;border:1px solid var(--lat-line);border-radius:8px;width:380px;max-width:calc(100vw - 16px);max-height:calc(100vh - 48px);overflow:auto;box-shadow:0 10px 30px #000a}.lat-pop header{font-size:11px;color:var(--lat-muted);margin-bottom:6px}.lat-pop-row{display:grid;grid-template-columns:minmax(0,1fr) 48px 96px;gap:6px;align-items:center;width:100%;background:none;border:0;text-align:left;padding:4px 0}.lat-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}.lat-value{text-align:right;font-variant-numeric:tabular-nums}.lat-muted{color:var(--lat-muted)}.lat-dot{display:inline-block;width:7px;height:7px;border-radius:2px;margin-right:6px}.lat-dot[data-status=none]{border:1px dashed var(--lat-muted)}.lat-dot[data-status=ok]{background:var(--lat-ok)}.lat-dot[data-status=warn]{background:var(--lat-warn)}.lat-dot[data-status=bad]{background:var(--lat-bad)}.lat-bad{color:var(--lat-bad)}.lat-warn{color:var(--lat-warn)}.lat-ok{color:var(--lat-ok)}
.lat-dialog{padding:0!important;width:min(640px,calc(100vw - 24px))!important;max-width:calc(100vw - 24px)!important;max-height:calc(100vh - 48px);overflow:auto;border:1px solid var(--lat-line);border-radius:8px;gap:0!important}.lat-header{display:flex;align-items:center;gap:8px;padding:10px;border-bottom:1px solid var(--lat-line);padding-right:38px;flex-wrap:wrap}.lat-header h2{font-size:13px;font-weight:600;margin:0}.lat-views{display:flex;border:1px solid var(--lat-line);border-radius:5px;overflow:hidden}.lat-views button{background:none;border:0;padding:2px 8px;color:var(--lat-muted);font-size:11.5px}.lat-views button[aria-pressed=true]{color:var(--lat-fg);background:var(--lat-surface)}.lat-range{display:flex;margin-left:auto;border:1px solid var(--lat-line);border-radius:5px;overflow:hidden}.lat-range button{background:none;border:0;padding:2px 7px;color:var(--lat-muted)}.lat-range button[aria-pressed=true]{color:var(--lat-fg);background:var(--lat-surface)}.lat-group{padding:8px 10px 3px;text-transform:uppercase;letter-spacing:.06em;font-size:10.5px;color:var(--lat-muted);margin:0}.lat-row{display:grid;grid-template-columns:minmax(0,1fr) 50px 52px 110px;align-items:center;gap:6px;padding:4px 10px;width:100%;background:none;border:0;text-align:left;font-size:12px}.lat-row[aria-expanded=true]{background:var(--lat-surface);box-shadow:inset 2px 0 0 var(--lat-cyan)}.lat-row-head{color:var(--lat-muted);font-size:10.5px}.lat-row svg{width:100%;height:22px}.lat-empty{color:var(--lat-muted);font-size:10.5px}.lat-detail{padding:8px 10px 10px;background:var(--lat-surface);border-block:1px solid var(--lat-line);min-width:0}.lat-chart{width:100%;height:auto;display:block;overflow:visible}.lat-chart text{font-size:10px;fill:var(--lat-muted)}.lat-legend{display:flex;gap:10px;flex-wrap:wrap;color:var(--lat-muted);font-size:10.5px}.lat-parts{margin-top:10px}.lat-part{display:grid;grid-template-columns:minmax(0,1fr) 50px 52px 110px;align-items:center;gap:6px;padding:3px 0;font-size:12px}.lat-part[data-tool=true] .lat-name{padding-left:14px}.lat-part[data-tool=true]{font-size:11px}.lat-share{display:flex;align-items:center;gap:6px;min-width:0}.lat-share i{display:block;height:6px;border-radius:2px;background:var(--lat-cyan);opacity:.7;flex:none}.lat-share span{font-size:10.5px}.lat-stages{display:flex;height:16px;border-radius:3px;overflow:hidden;margin:8px 0 4px}.lat-notice{padding:8px 10px;color:var(--lat-muted);font-size:11px}.lat-retry{background:none;border:1px solid var(--lat-line);border-radius:4px;padding:1px 6px}.lat-chip:focus-visible,.hermes-latency button:focus-visible{outline:1px solid var(--lat-cyan);outline-offset:2px}
.lat-gw-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;padding:8px 10px;border-bottom:1px solid var(--lat-line)}.lat-gw-kpi{background:var(--lat-surface);border:1px solid var(--lat-line);border-radius:6px;padding:6px 8px;min-width:0}.lat-gw-kpi-label{font-size:10px;text-transform:uppercase;letter-spacing:.05em;color:var(--lat-muted)}.lat-gw-kpi-val{font-size:13px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.lat-gw-kpi-sub{font-size:10.5px;color:var(--lat-muted);font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.lat-gw-tabs{display:flex;gap:4px;flex-wrap:wrap;padding:7px 10px;border-bottom:1px solid var(--lat-line)}.lat-gw-tabs button{background:none;border:1px solid var(--lat-line);border-radius:4px;padding:2px 7px;font-size:11px;color:var(--lat-muted)}.lat-gw-tabs button[aria-pressed=true]{color:var(--lat-fg);border-color:var(--lat-cyan);background:var(--lat-surface)}.lat-gw-banner{padding:6px 10px;font-size:10.5px;color:var(--lat-muted);background:var(--lat-surface);border-bottom:1px solid var(--lat-line)}.lat-gw-row{display:grid;grid-template-columns:minmax(0,1fr) 40px 48px 48px 48px 50px;align-items:center;gap:6px;padding:4px 10px;width:100%;background:none;border:0;text-align:left;font-size:11.5px}.lat-gw-row[aria-expanded=true]{background:var(--lat-surface);box-shadow:inset 2px 0 0 var(--lat-cyan)}.lat-gw-row-head{color:var(--lat-muted);font-size:10.5px}.lat-gw-loop-row{display:grid;grid-template-columns:minmax(0,1fr) 48px 54px 54px 52px;align-items:center;gap:6px;padding:4px 10px;font-size:11.5px}.lat-gw-slow-row{display:grid;grid-template-columns:62px minmax(0,1fr) 52px 54px 76px;align-items:center;gap:6px;padding:4px 10px;font-size:11.5px}.lat-gw-slow-row>:last-child{white-space:nowrap}.lat-gw-kv{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:11px;color:var(--lat-muted);font-variant-numeric:tabular-nums}.lat-gw-kv strong{color:var(--lat-fg);font-weight:500}.lat-gw-badge{display:inline-block;padding:0 5px;border:1px solid var(--lat-line);border-radius:3px;font-size:10px;color:var(--lat-muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
@media(max-width:500px){.lat-row{grid-template-columns:minmax(0,1fr) 40px 44px 90px;gap:4px}.lat-pop-row{grid-template-columns:minmax(0,1fr) 42px 70px}.lat-slow time{display:none}.lat-gw-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.lat-gw-row{grid-template-columns:minmax(0,1fr) 34px 44px 44px 46px}.lat-gw-row .lat-gw-p99{display:none}}
`

export function duration(ms) {
  if (ms == null || !Number.isFinite(ms)) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  if (ms < 60000) return `${+(ms / 1000).toFixed(1)}s`
  if (ms < 3600000) return `${+(ms / 60000).toFixed(1)}m`
  return `${+(ms / 3600000).toFixed(1)}h`
}

// Gaps stay gaps. Zero is measured; missing is never drawn at zero.
export function pathFor(points, field, width, height, max, left = 2, top = 2) {
  let drawing = false
  return points.map((point, i) => {
    if (point[field] == null) { drawing = false; return '' }
    const x = left + i * (width - left - 2) / Math.max(1, points.length - 1)
    const y = top + (height - top - 2) * (1 - point[field] / max)
    const part = `${drawing ? 'L' : 'M'}${x.toFixed(2)},${y.toFixed(2)}`
    drawing = true
    return part
  }).join(' ')
}

// An isolated observation has no line segment; draw it explicitly (zero too).
export function isolatedPoints(points, field, width, height, max, left = 2, top = 2) {
  return points.flatMap((p, i) => p[field] != null && points[i - 1]?.[field] == null && points[i + 1]?.[field] == null
    ? [h('circle', { key: `${field}-${i}`, 'data-observation': field, cx: left + i * (width - left - 2) / Math.max(1, points.length - 1), cy: top + (height - top - 2) * (1 - p[field] / max), r: 2, fill: field === 'p90' ? 'var(--lat-cyan)' : 'var(--lat-muted)' })] : [])
}

export function Spark({ points = [], target, width = 96, height = 22 }) {
  const max = Math.max(1, target || 0, ...points.map(p => p.p90 || 0)) * 1.1
  return h('svg', { width, height, viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': '8-day first-reply p90 history', 'data-testid': 'spark' },
    target > 0 && h('line', { x1: 0, x2: width, y1: height - 2 - target / max * (height - 4), y2: height - 2 - target / max * (height - 4), stroke: 'var(--lat-line)', strokeDasharray: '2 2' }),
    h('path', { d: pathFor(points, 'p50', width, height, max), fill: 'none', stroke: 'var(--lat-muted)', strokeWidth: 1 }),
    h('path', { d: pathFor(points, 'p90', width, height, max), fill: 'none', stroke: 'var(--lat-cyan)', strokeWidth: 1.5 }),
    isolatedPoints(points, 'p50', width, height, max), isolatedPoints(points, 'p90', width, height, max))
}

function History({ row, range }) {
  const points = range === '24h' ? row.hours || [] : row.series || []
  const max = Math.max(1, row.target_p90 || 0, ...points.map(p => p.p90 || 0)) * 1.1
  const y = v => 118 - v / max * 108
  return h('svg', { className: 'lat-chart', viewBox: '0 0 600 144', role: 'img', 'aria-label': `${row.label} history with target` },
    [0, max / 2, max].map(v => h('g', { key: v }, h('line', { x1: 48, x2: 590, y1: y(v), y2: y(v), stroke: 'var(--lat-line)' }), h('text', { x: 44, y: y(v) + 3, textAnchor: 'end' }, duration(v)))),
    h('line', { x1: 48, x2: 590, y1: y(row.target_p90), y2: y(row.target_p90), stroke: 'var(--lat-warn)', strokeDasharray: '4 3', 'data-testid': 'target-line' }),
    h('text', { x: 590, y: Math.max(12, y(row.target_p90) - 4), textAnchor: 'end' }, `target p90 ${duration(row.target_p90)}`),
    h('path', { d: pathFor(points, 'p50', 592, 120, max, 48, 10), fill: 'none', stroke: 'var(--lat-muted)', strokeWidth: 1.2 }),
    h('path', { d: pathFor(points, 'p90', 592, 120, max, 48, 10), fill: 'none', stroke: 'var(--lat-cyan)', strokeWidth: 1.8 }),
    isolatedPoints(points, 'p50', 592, 120, max, 48, 10), isolatedPoints(points, 'p90', 592, 120, max, 48, 10),
    points.length > 0 && [0, points.length - 1].map((i, n) => h('text', { key: n, x: n ? 590 : 48, y: 138, textAnchor: n ? 'end' : 'start' }, points[i].day || new Date(points[i].hour * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))))
}

function Dot({ status }) { return h('span', { className: 'lat-dot', 'data-status': status, title: { none: 'Not measured', ok: 'Within target', warn: 'Above target', bad: 'More than 2× target' }[status] }) }

export async function openSample(ctx, sample) {
  // The server supplies identity, the local registry supplies transport routes.
  const link = sample.link
  if (['pr', 'run'].includes(link?.kind) && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/(?:pull|actions\/runs)\/[1-9]\d*$/.test(link.url)) return ctx.os.openExternal(link.url)
  const gateway = host.state.gateways.get().find(g => g.id === link?.gateway)
  if (!gateway || !SAFE.test(link?.profile || '') || !SAFE.test(link?.id || '')) throw Error('Sample owner route is not available')
  if (link.kind === 'session') return host.openSession(link.id, { route: { connectionId: gateway.id, mode: gateway.kind === 'local' ? 'local' : 'remote', profile: link.profile, targetProfile: link.profile } })
  if (link.kind === 'card' && SAFE.test(link.board || '') && typeof window.__hermesKanbanOpenTask === 'function' && window.__hermesKanbanOpenTask.supportsQualifiedOwners === true) return window.__hermesKanbanOpenTask(link.id, link.board, gateway.id, link.profile)
  throw Error('Sample owner route is not available')
}

const PART_LABELS = { model: 'Model responses', tools: 'Tool calls' }
const MAX_TOOLS = 8

function Components({ parts }) {
  // Per-turn split of the parent timer; values are per turn, share is of all turn time.
  const turns = parts.find(p => p.name === 'model')?.n || 0
  const rows = [...parts.filter(p => !p.name.startsWith('tool:')), ...parts.filter(p => p.name.startsWith('tool:')).slice(0, MAX_TOOLS)]
  return h('div', { className: 'lat-parts', 'data-testid': 'metric-components' },
    h('div', { className: 'lat-part lat-row-head' }, h('span', null, 'where the time goes, per turn'), h('span', { className: 'lat-value' }, 'p50'), h('span', { className: 'lat-value' }, 'p90'), h('span', null, 'share of time')),
    rows.map(p => {
      const tool = p.name.startsWith('tool:')
      const share = p.share == null ? null : Math.max(0, Math.min(1, p.share))
      return h('div', { key: p.name, className: 'lat-part', 'data-part': p.name, 'data-tool': tool },
        h('span', { className: 'lat-name', title: tool && turns ? `used in ${Math.round(100 * p.n / turns)}% of turns` : undefined }, tool ? p.name.slice(5) : PART_LABELS[p.name] || p.name, tool && turns ? h('span', { className: 'lat-muted' }, ` · ${Math.round(100 * p.n / turns)}% of turns`) : null),
        h('span', { className: 'lat-value' }, duration(p.p50)), h('span', { className: 'lat-value' }, duration(p.p90)),
        h('span', { className: 'lat-share' }, h('i', { style: { width: share == null ? 0 : `${Math.max(1, share * 70)}px` } }), h('span', { className: 'lat-muted' }, share == null ? '—' : `${Math.round(share * 100)}%`)))
    }))
}

function Detail({ ctx, row, range }) {
  const stages = row.turn_trace?.trace_id ? row.stages || [] : []
  const parts = row.components || []
  return h('section', { className: 'lat-detail', id: `lat-detail-${row.id}`, 'data-testid': 'metric-detail' },
    row.n ? h(History, { row, range }) : h('p', { className: 'lat-muted' }, row.collection_label || 'not measured yet'),
    h(InstrumentationLink, { ctx, ref: row.instrumentation_card }),
    h('div', { className: 'lat-legend' }, h('span', { style: { color: 'var(--lat-cyan)' } }, '— p90'), h('span', null, '— p50'), h('span', null, '-- target'), h('span', null, `n=${row.n}`)),
    parts.length > 0 && h(Components, { parts }),
    stages.length > 0 && h('div', null,
      h('p', { className: 'lat-muted' }, `Latest traced turn · ${duration(row.turn_trace.end_to_end_ms)} end to end`),
      h('div', { className: 'lat-stages', 'aria-label': 'Stage split' }, stages.map((s, i) => h('span', { key: s.name, 'data-measured': s.dur_ms != null, title: `${s.name}: ${s.dur_ms == null ? 'unmeasured' : duration(s.dur_ms)}`, style: { flexGrow: s.dur_ms == null ? 0 : s.dur_ms, flexBasis: s.dur_ms == null ? '8px' : 0, background: s.dur_ms == null ? 'var(--lat-line)' : 'var(--lat-cyan)', opacity: .35 + .6 * (i + 1) / stages.length } }))),
      h('div', { className: 'lat-legend' }, stages.map(s => h('span', { key: s.name }, `${s.name} ${s.dur_ms == null ? 'unmeasured' : duration(s.dur_ms)}`)))),
  )
}

const GW_TABS = [
  { id: 'http', label: 'HTTP API' },
  { id: 'rpc', label: 'WS RPC' },
  { id: 'turn_stages', label: 'Turns' },
  { id: 'api_ctrl', label: 'API / Ctrl' },
  { id: 'loops', label: 'Loops & CPU' },
  { id: 'slow', label: 'Slow Spans' },
]

function fmtCount(n) {
  if (n == null || !Number.isFinite(n)) return '—'
  if (n >= 1000000) return `${+(n / 1000000).toFixed(1)}M`
  if (n >= 1000) return `${+(n / 1000).toFixed(1)}k`
  return String(Math.round(n))
}

function p90Class(ms) {
  if (ms == null || !Number.isFinite(ms)) return 'lat-muted'
  if (ms >= 1000) return 'lat-bad'
  if (ms >= 250) return 'lat-warn'
  return 'lat-ok'
}

function TimingRowDetail({ row }) {
  const phases = Array.isArray(row.phases) ? row.phases : []
  const items = [
    row.wall_ms_sum > 0 && ['total', duration(row.wall_ms_sum)],
    row.avg_ms != null && ['avg', duration(row.avg_ms)],
    row.cpu_ms_sum > 0 && ['cpu', `${duration(row.cpu_ms_sum)} (${duration(row.cpu_avg_ms)}/req)`],
    row.ttfb_avg_ms != null && ['ttfb', `${duration(row.ttfb_avg_ms)} avg · ${duration(row.ttfb_max_ms)} max`],
    row.queue_avg_ms != null && ['queue/wait', `${duration(row.queue_avg_ms)} avg · ${duration(row.queue_max_ms)} max`],
    row.worker_avg_ms != null && ['worker', `${duration(row.worker_avg_ms)} avg · ${duration(row.worker_max_ms)} max`],
    row.dispatch_avg_ms != null && ['dispatch', duration(row.dispatch_avg_ms)],
    row.errors > 0 && ['errors', String(row.errors)],
    row.avg_kb > 0 && ['payload', `${row.avg_kb} KB avg · ${row.total_mb} MB total`],
    row.source && ['source', row.source],
  ].filter(Boolean)
  return h('section', { className: 'lat-detail', 'data-testid': 'gateway-row-detail' },
    h('div', { className: 'lat-gw-kv' }, items.map(([k, v]) => h('span', { key: k }, `${k} `, h('strong', null, v)))),
    phases.length > 0 && h('div', { className: 'lat-parts' },
      h('div', { className: 'lat-part lat-row-head' }, h('span', null, 'internal read phases'), h('span', { className: 'lat-value' }, 'p50'), h('span', { className: 'lat-value' }, 'p90'), h('span', null, 'share')),
      phases.map(p => {
        const share = p.share == null ? null : Math.max(0, Math.min(1, p.share))
        return h('div', { key: p.name, className: 'lat-part', 'data-phase': p.name },
          h('span', { className: 'lat-name', title: p.name }, p.name),
          h('span', { className: 'lat-value' }, duration(p.p50_ms)),
          h('span', { className: 'lat-value' }, duration(p.p90_ms)),
          h('span', { className: 'lat-share' }, h('i', { style: { width: share == null ? 0 : `${Math.max(1, share * 70)}px` } }), h('span', { className: 'lat-muted' }, share == null ? '—' : `${Math.round(share * 100)}%`)))
      })))
}

function TimingTable({ rows, emptyText, expanded, setExpanded, idPrefix }) {
  if (!rows || rows.length === 0) return h('div', { className: 'lat-notice' }, emptyText)
  return h('div', null,
    h('div', { className: 'lat-gw-row lat-gw-row-head' },
      h('span', null, 'operation'),
      h('span', { className: 'lat-value' }, 'n'),
      h('span', { className: 'lat-value' }, 'p50'),
      h('span', { className: 'lat-value' }, 'p90'),
      h('span', { className: 'lat-value lat-gw-p99' }, 'p99'),
      h('span', { className: 'lat-value' }, 'max')),
    rows.map(row => {
      const id = `${idPrefix}:${row.key}`
      const open = expanded === id
      return h('div', { key: id },
        h('button', { type: 'button', className: 'lat-gw-row', 'data-gw-key': row.key, 'aria-expanded': open, onClick: () => setExpanded(open ? null : id) },
          h('span', { className: 'lat-name', title: row.key }, row.key, row.errors > 0 && h('span', { className: 'lat-bad' }, ` · ${row.errors} err`)),
          h('span', { className: 'lat-value lat-muted' }, fmtCount(row.count)),
          h('span', { className: 'lat-value lat-muted' }, duration(row.p50_ms)),
          h('span', { className: `lat-value ${p90Class(row.p90_ms)}` }, duration(row.p90_ms)),
          h('span', { className: 'lat-value lat-muted lat-gw-p99' }, duration(row.p99_ms)),
          h('span', { className: 'lat-value' }, duration(row.max_ms))),
        open && h(TimingRowDetail, { row }))
    }))
}

function LoopsAndHealth({ data }) {
  const processes = data.processes || []
  const loops = data.loops || []
  const unaccounted = data.unaccounted || []
  const gc = data.gc || []
  const slowCbs = data.slow_callbacks || []
  return h('div', { 'data-testid': 'gateway-loops-view' },
    processes.length > 0 && h('section', null,
      h('h3', { className: 'lat-group' }, 'Processes'),
      h('div', { className: 'lat-gw-loop-row lat-gw-row-head' }, h('span', null, 'role · pid'), h('span', { className: 'lat-value' }, 'cores'), h('span', { className: 'lat-value' }, 'acct'), h('span', { className: 'lat-value' }, 'gen2'), h('span', { className: 'lat-value' }, 'uptime')),
      processes.map(p => h('div', { key: `${p.role}-${p.pid}`, className: 'lat-gw-loop-row' },
        h('span', { className: 'lat-name' }, `${p.role} · #${p.pid}`),
        h('span', { className: 'lat-value' }, `${p.cores}c`),
        h('span', { className: 'lat-value lat-muted' }, `${p.accounted_pct}%`),
        h('span', { className: `lat-value ${p90Class(p.gen2_max_wall_ms)}` }, duration(p.gen2_max_wall_ms)),
        h('span', { className: 'lat-value lat-muted' }, duration(p.uptime_s * 1000))))),
    h('section', null,
      h('h3', { className: 'lat-group' }, 'Top Background Loops (by CPU)'),
      loops.length === 0 ? h('div', { className: 'lat-notice' }, 'No loop-accounting data yet.') : h('div', null,
        h('div', { className: 'lat-gw-loop-row lat-gw-row-head' }, h('span', null, 'loop'), h('span', { className: 'lat-value' }, 'runs'), h('span', { className: 'lat-value' }, 'cpu'), h('span', { className: 'lat-value' }, 'wall'), h('span', { className: 'lat-value' }, 'max')),
        loops.slice(0, 15).map(l => h('div', { key: `${l.role}:${l.name}`, className: 'lat-gw-loop-row', 'data-loop': l.name },
          h('span', { className: 'lat-name', title: `${l.role}: ${l.name}` }, l.name),
          h('span', { className: 'lat-value lat-muted' }, fmtCount(l.runs)),
          h('span', { className: 'lat-value' }, duration(l.cpu_s * 1000)),
          h('span', { className: 'lat-value lat-muted' }, duration(l.wall_s * 1000)),
          h('span', { className: `lat-value ${p90Class(l.cpu_max_ms)}` }, duration(l.cpu_max_ms)))))),
    unaccounted.length > 0 && h('section', null,
      h('h3', { className: 'lat-group' }, 'Unaccounted Thread CPU'),
      h('div', { className: 'lat-gw-loop-row lat-gw-row-head' }, h('span', null, 'thread family'), h('span', { className: 'lat-value' }, 'role'), h('span', { className: 'lat-value' }, 'unacct'), h('span', { className: 'lat-value' }, 'total'), h('span', { className: 'lat-value' }, 'share')),
      unaccounted.slice(0, 10).map(u => h('div', { key: `${u.role}:${u.family}`, className: 'lat-gw-loop-row', 'data-unaccounted': u.family },
        h('span', { className: 'lat-name', title: u.family }, u.family),
        h('span', { className: 'lat-value lat-muted' }, u.role),
        h('span', { className: 'lat-value lat-warn' }, duration(u.unaccounted_cpu_s * 1000)),
        h('span', { className: 'lat-value lat-muted' }, duration(u.cpu_s * 1000)),
        h('span', { className: 'lat-value lat-muted' }, `${u.unaccounted_pct}%`)))),
    gc.length > 0 && h('section', null,
      h('h3', { className: 'lat-group' }, 'Python GC Pauses'),
      h('div', { className: 'lat-gw-loop-row lat-gw-row-head' }, h('span', null, 'generation'), h('span', { className: 'lat-value' }, 'runs'), h('span', { className: 'lat-value' }, 'wall'), h('span', { className: 'lat-value' }, 'max'), h('span', { className: 'lat-value' }, 'objs')),
      gc.map(g => h('div', { key: `${g.role}-g${g.generation}`, className: 'lat-gw-loop-row' },
        h('span', { className: 'lat-name' }, `${g.role} · Gen ${g.generation}`),
        h('span', { className: 'lat-value lat-muted' }, fmtCount(g.runs)),
        h('span', { className: 'lat-value' }, duration(g.wall_s * 1000)),
        h('span', { className: `lat-value ${p90Class(g.max_wall_ms)}` }, duration(g.max_wall_ms)),
        h('span', { className: 'lat-value lat-muted' }, fmtCount(g.collected))))),
    slowCbs.length > 0 && h('section', null,
      h('h3', { className: 'lat-group' }, 'Slow Event-Loop Callbacks'),
      h('div', { className: 'lat-gw-loop-row lat-gw-row-head' }, h('span', null, 'callback'), h('span', { className: 'lat-value' }, 'role'), h('span', { className: 'lat-value' }, 'n'), h('span', { className: 'lat-value' }, 'total'), h('span', { className: 'lat-value' }, 'max')),
      slowCbs.slice(0, 10).map(cb => h('div', { key: `${cb.role}:${cb.name}`, className: 'lat-gw-loop-row' },
        h('span', { className: 'lat-name', title: cb.name }, cb.name),
        h('span', { className: 'lat-value lat-muted' }, cb.role),
        h('span', { className: 'lat-value lat-muted' }, fmtCount(cb.count)),
        h('span', { className: 'lat-value' }, duration(cb.total_s * 1000)),
        h('span', { className: `lat-value ${p90Class(cb.max_ms)}` }, duration(cb.max_ms))))))
}

function SlowSpansTable({ spans }) {
  if (!spans || spans.length === 0) return h('div', { className: 'lat-notice' }, 'No slow spans recorded above threshold.')
  return h('div', { 'data-testid': 'gateway-slow-spans' },
    h('div', { className: 'lat-gw-slow-row lat-gw-row-head' }, h('span', null, 'surface'), h('span', null, 'operation'), h('span', { className: 'lat-value' }, 'wall'), h('span', { className: 'lat-value' }, 'wait/ttfb'), h('span', { className: 'lat-value' }, 'time')),
    spans.slice(0, 30).map((s, i) => h('div', { key: `${s.category}-${s.key}-${s.at}-${i}`, className: 'lat-gw-slow-row' },
      h('span', { className: 'lat-gw-badge' }, s.category),
      h('span', { className: 'lat-name', title: s.key }, s.key, s.error && h('span', { className: 'lat-bad' }, ' err')),
      h('span', { className: `lat-value ${p90Class(s.wall_ms)}` }, duration(s.wall_ms)),
      h('span', { className: 'lat-value lat-muted' }, duration(s.queue_ms != null ? s.queue_ms : s.ttfb_ms)),
      h('span', { className: 'lat-value lat-muted' }, s.at ? new Date(s.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'))))
}

export function GatewayView({ data, error, retry }) {
  const [subtab, setSubtab] = useState('http')
  const [expanded, setExpanded] = useState(null)
  if (error) return h('div', { className: 'lat-notice', role: 'alert' }, 'Gateway execution timing is unavailable. ', h('button', { type: 'button', className: 'lat-retry', onClick: retry }, 'Retry'))
  if (!data) return h('div', { className: 'lat-notice' }, 'Loading gateway telemetry…')
  const summary = data.summary || {}
  const cats = data.categories || {}
  const cbThresh = data.processes?.[0]?.slow_callback_threshold_ms || 100
  const counts = {
    http: cats.http?.rows?.length || 0,
    rpc: cats.rpc?.rows?.length || 0,
    turn_stages: cats.turn_stages?.rows?.length || 0,
    api_ctrl: (cats.api_server?.rows?.length || 0) + (cats.control?.rows?.length || 0),
    loops: data.loops?.length || 0,
    slow: data.slow_spans?.length || 0,
  }
  return h('div', { 'data-testid': 'gateway-view' },
    h('div', { className: 'lat-gw-kpis', 'data-testid': 'gateway-kpis' },
      h('div', { className: 'lat-gw-kpi' },
        h('div', { className: 'lat-gw-kpi-label' }, 'CPU'),
        h('div', { className: 'lat-gw-kpi-val' }, `${summary.total_cores ?? 0} cores`),
        h('div', { className: 'lat-gw-kpi-sub' }, summary.accounted_pct != null ? `${summary.accounted_pct}% accounted` : 'no process snapshot')),
      h('div', { className: 'lat-gw-kpi' },
        h('div', { className: 'lat-gw-kpi-label' }, 'Gen-2 GC'),
        h('div', { className: `lat-gw-kpi-val ${p90Class(summary.gen2_max_wall_ms)}` }, duration(summary.gen2_max_wall_ms)),
        h('div', { className: 'lat-gw-kpi-sub' }, `${fmtCount(summary.gen2_runs ?? 0)} runs · max pause`)),
      h('div', { className: 'lat-gw-kpi' },
        h('div', { className: 'lat-gw-kpi-label' }, 'Slow CBs'),
        h('div', { className: `lat-gw-kpi-val ${(summary.slow_callbacks || 0) > 0 ? 'lat-warn' : 'lat-ok'}` }, fmtCount(summary.slow_callbacks ?? 0)),
        h('div', { className: 'lat-gw-kpi-sub' }, `>${duration(cbThresh)} event loop`)),
      h('div', { className: 'lat-gw-kpi' },
        h('div', { className: 'lat-gw-kpi-label' }, 'HTTP Vol'),
        h('div', { className: 'lat-gw-kpi-val' }, `${fmtCount(summary.http_requests ?? 0)} req`),
        h('div', { className: 'lat-gw-kpi-sub' }, `${summary.http_response_mb ?? 0} MB out`))),
    !data.has_execution_timings && h('div', { className: 'lat-gw-banner', 'data-testid': 'gateway-fallback-banner' }, 'Showing live loop-accounting & request-stages data · deploy core execution timing for WS RPC, turn stages, and full HTTP histograms.'),
    h('div', { className: 'lat-gw-tabs', 'aria-label': 'Gateway surfaces', 'data-testid': 'gateway-subtabs' }, GW_TABS.map(t => h('button', { key: t.id, type: 'button', 'aria-pressed': subtab === t.id, onClick: () => { setSubtab(t.id); setExpanded(null) } }, t.label, counts[t.id] > 0 ? ` (${counts[t.id]})` : ''))),
    subtab === 'http' && h(TimingTable, { rows: cats.http?.rows, emptyText: 'No HTTP route timings recorded yet.', expanded, setExpanded, idPrefix: 'http' }),
    subtab === 'rpc' && h(TimingTable, { rows: cats.rpc?.rows, emptyText: 'No WebSocket JSON-RPC timings recorded yet.', expanded, setExpanded, idPrefix: 'rpc' }),
    subtab === 'turn_stages' && h(TimingTable, { rows: cats.turn_stages?.rows, emptyText: 'No agent turn stage timings recorded yet.', expanded, setExpanded, idPrefix: 'turn' }),
    subtab === 'api_ctrl' && h('div', null,
      h('h3', { className: 'lat-group' }, 'Gateway API Server'),
      h(TimingTable, { rows: cats.api_server?.rows, emptyText: 'No API server route timings recorded yet.', expanded, setExpanded, idPrefix: 'api' }),
      h('h3', { className: 'lat-group' }, 'Control Socket Verbs'),
      h(TimingTable, { rows: cats.control?.rows, emptyText: 'No control socket verb timings recorded yet.', expanded, setExpanded, idPrefix: 'ctrl' })),
    subtab === 'loops' && h(LoopsAndHealth, { data }),
    subtab === 'slow' && h(SlowSpansTable, { spans: data.slow_spans }))
}

export function LedgerPanel({ ctx, payload, range, setRange, selected, setSelected, live, error, retry, view: controlledView, setView: setControlledView, gatewayData, gatewayError, retryGateway, gatewayTargets = [], gatewayTarget, setGatewayTarget }) {
  const [localView, setLocalView] = useState('ledger')
  const view = controlledView ?? localView
  const setView = setControlledView ?? setLocalView
  const activePayload = view === 'gateway' ? gatewayData : payload
  return h('div', { className: 'hermes-latency', 'data-testid': 'ledger-panel' },
    h('header', { className: 'lat-header' },
      h(DialogTitle, null, 'Latency'),
      h('div', { className: 'lat-views', 'aria-label': 'Latency view' },
        h('button', { type: 'button', 'aria-pressed': view === 'ledger', onClick: () => setView('ledger') }, 'Ledger'),
        h('button', { type: 'button', 'aria-pressed': view === 'gateway', onClick: () => setView('gateway') }, 'Gateway')),
      view === 'ledger'
        ? h('div', { className: 'lat-range', 'aria-label': 'History range' }, RANGES.map(r => h('button', { key: r, 'aria-pressed': range === r, onClick: () => setRange(r) }, r)))
        : gatewayTargets.length > 1 && h('div', { className: 'lat-range', 'aria-label': 'Gateway target' }, gatewayTargets.map(g => h('button', { key: g.id, type: 'button', 'aria-pressed': gatewayTarget === g.id, onClick: () => setGatewayTarget?.(g.id) }, g.label)))),
    view === 'gateway'
      ? h(GatewayView, { data: gatewayData, error: gatewayError, retry: retryGateway })
      : h('div', null,
        h('div', { className: 'lat-row lat-row-head' }, h('span', null, 'operation'), h('span', { className: 'lat-value' }, 'p50'), h('span', { className: 'lat-value' }, 'p90'), h('span', null, '8 days')),
        error ? h('div', { className: 'lat-notice', role: 'alert' }, 'Latency is unavailable. ', h('button', { className: 'lat-retry', onClick: retry }, 'Retry')) : !payload ? h('div', { className: 'lat-notice' }, 'Loading latency…') : payload.groups.map(group => h('section', { key: group.label }, h('h3', { className: 'lat-group' }, group.label), group.rows.map(row => h('div', { key: row.id },
          h('button', { className: 'lat-row', 'data-metric': row.id, 'aria-expanded': selected === row.id, 'aria-controls': `lat-detail-${row.id}`, onClick: () => setSelected(selected === row.id ? null : row.id) },
            h('span', { className: 'lat-name', title: row.label }, h(Dot, { status: row.status }), row.label),
            h('span', { className: 'lat-value lat-muted' }, duration(row.p50)), h('span', { className: `lat-value lat-${row.status}` }, duration(row.p90)),
            row.n ? h(Spark, { points: row.spark, target: row.target_p90 }) : h('span', { className: 'lat-empty' }, row.collection_label || 'not measured yet')),
          selected === row.id && h(Detail, { ctx, row, range })))))),
    h('footer', { className: 'lat-notice' }, view === 'gateway' ? 'Gateway telemetry · refreshes every 15s' : live ? 'Live · hub measurements' : 'Not live · refreshes every 30s', activePayload?.at && ` · observed ${new Date(activePayload.at * 1000).toLocaleTimeString()}`))
}

// IDs generated without an OTel SDK; no prompts, bodies, URLs, query or credentials.
export function makeSpan(event, crypto = globalThis.crypto) {
  if (!UI_METRICS.includes(event?.name) || !Number.isFinite(event.start_ms) || !Number.isFinite(event.duration_ms) || event.duration_ms < 0 || event.duration_ms > 3600000) return null
  const id = bytes => Array.from(crypto.getRandomValues(new Uint8Array(bytes)), n => n.toString(16).padStart(2, '0')).join('')
  const attributes = { 'service.name': 'hermes-desktop', 'host.name': SAFE.test(event.host || '') && event.host.length <= 100 ? event.host : 'desktop' }
  for (const [source, target] of [['session_id', 'hermes.session_id'], ['card_id', 'hermes.card_id'], ['pr', 'hermes.pr'], ['gateway', 'hermes.gateway'], ['profile', 'hermes.profile'], ['board', 'hermes.board']]) if (typeof event[source] === 'string' && SAFE.test(event[source])) attributes[target] = event[source]
  const start = BigInt(Math.round(event.start_ms * 1e6))
  const result = { trace_id: /^[a-f0-9]{32}$/.test(event.trace_id || '') && !/^0+$/.test(event.trace_id) ? event.trace_id : id(16), span_id: id(8), name: event.name, start_time_unix_nano: String(start), end_time_unix_nano: String(start + BigInt(Math.round(event.duration_ms * 1e6))), attributes }
  if (/^[a-f0-9]{16}$/.test(event.parent_span_id || '') && !/^0+$/.test(event.parent_span_id)) result.parent_span_id = event.parent_span_id
  return result
}

// The core emits this only after the first matching assistant prose painted.
// Preserve its pre-send root identity; never manufacture a replacement trace.
export function makeTurnSpans(event, crypto = globalThis.crypto) {
  if (event?.name !== 'turn.send' || !/^[a-f0-9]{32}$/.test(event.trace_id || '') || /^0+$/.test(event.trace_id) || !/^[a-f0-9]{16}$/.test(event.root_span_id || '') || /^0+$/.test(event.root_span_id)) return []
  const span = makeSpan({ ...event, name: 'ui.session_switch' }, crypto)
  if (!span) return []
  const root = { ...span, name: 'turn.send', span_id: event.root_span_id }
  delete root.parent_span_id
  const painted = { ...span, name: 'turn.painted', parent_span_id: root.span_id, start_time_unix_nano: root.end_time_unix_nano }
  return [root, painted]
}

export function hubConnection(gateways = host.state.gateways.get()) {
  const list = Array.isArray(gateways) ? gateways : []
  return list.find(g => g.id === 'hermes-hub')?.id || list.find(g => g.kind !== 'local' && /\bhub\b/i.test(`${g.id} ${g.label || ''}`))?.id || null
}
export function hubRest(ctx, path, options = {}) {
  const connectionId = hubConnection()
  if (!connectionId) return Promise.reject(Error('No hub connection configured'))
  return ctx.rest(path, { ...options, connectionId, profile: 'default' })
}

export function spanQueue(ctx, now = Date.now) {
  let queue = ctx.storage.get('pending-spans', []), sending = false, disposed = false
  if (!Array.isArray(queue)) queue = []
  const fresh = () => { queue = queue.filter(s => { try { const age = now() - Number(BigInt(s.start_time_unix_nano) / 1000000n); return age >= -60000 && age < 3600000 } catch { return false } }).slice(-500); ctx.storage.set('pending-spans', queue) }
  const flush = async () => {
    if (sending || disposed) return
    fresh()
    if (!queue.length) return
    sending = true
    const batch = queue.slice(0, 100)
    try { await hubRest(ctx, '/v1/spans', { method: 'POST', body: { spans: batch } }); queue = queue.filter(s => !batch.includes(s)); fresh() } catch { /* keep identifiers only, for at most 1h */ } finally { sending = false }
  }
  return { add(event) { const spans = event?.name === 'turn.send' ? makeTurnSpans(event) : [makeSpan(event)].filter(Boolean); if (spans.length) { queue.push(...spans); fresh() } }, flush, dispose() { disposed = true }, size() { fresh(); return queue.length } }
}

function useLedger(ctx, range) {
  const client = useQueryClient()
  const activeConnection = useValue(host.state.connectionId)
  const gateways = useValue(host.state.gateways)
  const connection = hubConnection(gateways)
  const [live, setLive] = useState(false)
  const key = ['latency', 'ledger', connection, range]
  const query = useQuery({ queryKey: key, queryFn: () => hubRest(ctx, `/v1/ledger?range=${range}`), refetchInterval: live ? false : 30000, refetchOnWindowFocus: true })
  useEffect(() => {
    setLive(false)
    let alive = true, last = 0
    // ctx.socket currently targets the active connection only. Never listen to
    // another gateway's series while reading/posting to the hub.
    const dispose = activeConnection === connection && connection ? ctx.socket(`/v1/events?range=${range}`, payload => {
      if (!alive || !payload?.groups || payload.range !== range) return
      last = Date.now(); setLive(true); client.setQueryData(['latency', 'ledger', connection, range], payload)
    }) : null
    // Unchanged snapshots need no push. The core socket has no close callback;
    // a quiet five-minute safety read both refreshes data and rechecks fallback.
    const timer = setInterval(() => { if (Date.now() - last > 300000) { setLive(false); client.invalidateQueries({ queryKey: ['latency', 'ledger', connection, range] }) } }, 30000)
    return () => { alive = false; clearInterval(timer); if (typeof dispose === 'function') dispose() }
  }, [ctx, range, client, activeConnection, connection])
  return { ...query, live }
}

function availableGatewayTargets(gateways) {
  const list = Array.isArray(gateways) ? gateways : []
  const hubId = hubConnection(list)
  const out = []
  if (hubId) out.push({ id: hubId, label: 'Hub' })
  const local = list.find(g => g.kind === 'local' && g.id !== hubId)
  if (local) out.push({ id: local.id, label: 'Local' })
  if (!out.length && list.length) out.push({ id: list[0].id, label: list[0].label || list[0].id })
  return out
}

function useGateway(ctx, enabled, targetId) {
  return useQuery({
    queryKey: ['latency', 'gateway', targetId],
    queryFn: () => targetId ? ctx.rest('/v1/gateway', { connectionId: targetId, profile: 'default' }) : hubRest(ctx, '/v1/gateway'),
    enabled: !!enabled && !!targetId,
    refetchInterval: enabled ? 15000 : false,
    refetchOnWindowFocus: true,
  })
}

export function LedgerSurface({ ctx }) {
  const [range, setRange] = useState('7d'), [selected, setSelected] = useState(null), [panel, setPanel] = useState(false), [hover, setHover] = useState(false)
  const [view, setView] = useState('ledger')
  const gateways = useValue(host.state.gateways)
  const targets = availableGatewayTargets(gateways)
  const [gatewayTarget, setGatewayTarget] = useState(null)
  const activeTarget = targets.some(t => t.id === gatewayTarget) ? gatewayTarget : (targets[0]?.id || null)
  const closeTimer = useRef(null)
  const query = useLedger(ctx, range)
  const gwQuery = useGateway(ctx, panel && view === 'gateway', activeTarget)
  const show = (id, nextView) => { setHover(false); if (nextView) setView(nextView); if (id) setSelected(id); setPanel(true) }
  useEffect(() => { const listener = e => show(e.detail?.metric, e.detail?.view); window.addEventListener(SHOW, listener); return () => { window.removeEventListener(SHOW, listener); clearTimeout(closeTimer.current) } }, [])
  const enter = () => { clearTimeout(closeTimer.current); if (!panel) setHover(true) }
  const leave = () => { clearTimeout(closeTimer.current); closeTimer.current = setTimeout(() => setHover(false), 150) }
  const chip = query.data?.chip
  return h('div', null,
    h(Popover, { open: hover && !panel, onOpenChange: setHover },
      h(PopoverTrigger, { asChild: true }, h('button', { className: 'hermes-latency lat-chip', type: 'button', 'aria-label': 'Latency', onPointerEnter: enter, onPointerLeave: leave, onFocus: enter, onBlur: leave, onClick: () => show() }, h('b', null, 'Latency'), h(Spark, { points: chip?.spark, width: 44, height: 14 }), h('span', { className: 'lat-bad', 'data-testid': 'latency-count', title: 'Metrics more than 2× target (24h p90)' }, chip ? chip.over_target_count : '—'))),
      h(PopoverContent, { className: 'hermes-latency lat-pop', side: 'top', align: 'end', sideOffset: 6, collisionPadding: 8, sticky: 'always', onPointerEnter: enter, onPointerLeave: leave, onFocus: enter, onBlur: leave, onOpenAutoFocus: e => e.preventDefault(), onCloseAutoFocus: e => e.preventDefault(), 'data-testid': 'latency-popover' },
        h(GrafanaLink), h('header', null, 'Latency · worst vs target · 24h p90'), chip?.worst.map(row => h('button', { className: 'lat-pop-row', key: row.id, onClick: () => show(row.id, 'ledger') }, h('span', { className: 'lat-name' }, h(Dot, { status: row.status }), row.label), h('span', { className: `lat-value lat-${row.status}` }, duration(row.p90)), h(Spark, { points: row.spark, target: row.target_p90 }))), chip?.worst.length === 0 && h('p', { className: 'lat-muted' }, 'not measured yet'))),
    h(Dialog, { open: panel, onOpenChange: setPanel }, h(DialogContent, { className: 'hermes-latency lat-dialog', 'aria-describedby': undefined }, h(LedgerPanel, { ctx, payload: query.data, range, setRange, selected, setSelected, live: query.live, error: query.isError, retry: query.refetch, view, setView, gatewayData: gwQuery.data, gatewayError: gwQuery.isError, retryGateway: gwQuery.refetch, gatewayTargets: targets, gatewayTarget: activeTarget, setGatewayTarget }))))
}

export function decodeWatch(encoded) {
  if (typeof encoded !== 'string' || encoded.length > 4096 || !/^[A-Za-z0-9_=-]+$/.test(encoded)) throw Error('Invalid latency proposal')
  const row = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(encoded.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))))
  if (!row || typeof row !== 'object' || Object.keys(row).sort().join(',') !== 'end,group,id,kind,label,source,start,target_p90,unit' || !['derived', 'span'].includes(row.kind) || row.unit !== 'ms' || !Number.isFinite(row.target_p90) || row.target_p90 <= 0) throw Error('Invalid latency proposal')
  for (const k of ['id', 'label', 'group', 'source', 'start', 'end']) if (typeof row[k] !== 'string' || !row[k] || row[k].length > 200) throw Error('Invalid latency proposal')
  return row
}

export function WatchProposal({ ctx, attrs, streaming = false }) {
  let proposal
  try { proposal = decodeWatch(attrs?.definition) } catch { return h('p', { role: 'alert' }, 'Invalid latency proposal; ask the agent to propose it again.') }
  return h(WatchCard, { key: attrs.definition, ctx, proposal, streaming })
}

function InstrumentationLink({ ctx, ref }) {
  const [error, setError] = useState('')
  if (!ref) return null
  return h('div', null, h('button', { type: 'button', onClick: () => Promise.resolve(openSample(ctx, { link: { kind: 'card', ...ref, gateway: hubConnection() } })).catch(() => setError('Instrumentation owner route is not available')) }, `Instrumentation: ${ref.id}`), error && h('p', { role: 'alert' }, error))
}

function WatchCard({ ctx, proposal, streaming }) {
  const client = useQueryClient()
  const [target, setTarget] = useState(String(proposal.target_p90)), [editing, setEditing] = useState(false), [pending, setPending] = useState(false), [result, setResult] = useState(null), [error, setError] = useState('')
  const value = Number(target)
  const valid = target.trim() !== '' && Number.isFinite(value) && value > 0 && value <= 90 * 86400000
  const add = async () => {
    if (pending || result || streaming || !valid) return
    setPending(true); setError('')
    try {
      const reply = await hubRest(ctx, '/v1/watch', { method: 'POST', body: { definition: { ...proposal, target_p90: value } }, timeoutMs: 60000 })
      if (!reply?.definition || typeof reply.added !== 'boolean') throw Error('Add was not confirmed')
      setResult(reply)
      client.invalidateQueries({ queryKey: ['latency', 'ledger'] })
    } catch { setError('Add was not confirmed. Retry the same definition; retries do not duplicate it.') } finally { setPending(false) }
  }
  return h('section', { className: 'hermes-latency lat-detail', 'data-testid': 'watch-proposal', 'aria-label': 'Latency definition' },
    h('strong', null, proposal.label),
    h('dl', null, h('dt', null, 'Start'), h('dd', null, proposal.start), h('dt', null, 'End'), h('dd', null, proposal.end), h('dt', null, 'Target p90'), h('dd', null, duration(value)), h('dt', null, 'History'), h('dd', null, proposal.kind === 'derived' ? 'Last 30 days · backfills within one collector cycle' : 'Collecting from Add date · new instrumentation required')),
    editing && h('label', null, 'Target p90 (ms) ', h('input', { type: 'number', min: 1, max: 90 * 86400000, value: target, onChange: e => setTarget(e.target.value), disabled: pending || !!result, 'aria-invalid': !valid })),
    !result && h('div', null, h('button', { type: 'button', disabled: streaming || pending || !valid, onClick: add }, pending ? 'Adding…' : 'Add'), ' ', h('button', { type: 'button', disabled: streaming || pending, onClick: () => setEditing(!editing) }, 'Change target')),
    result && h('p', { role: 'status' }, proposal.kind === 'derived' ? 'Added · 30-day backfill on the next collector cycle' : 'Added · collecting from today'),
    h(InstrumentationLink, { ctx, ref: result?.definition?.instrumentation_card }), error && h('p', { role: 'alert' }, error))
}

export default {
  id: 'latency', name: 'Latency',
  register(ctx) {
    grafanaOs = ctx.os
    const style = document.createElement('style'); style.textContent = CSS; document.head.appendChild(style)
    ctx.register({ id: 'watch-definition', area: TRANSCRIPT_DIRECTIVE_AREA, data: { name: 'latency-watch', render: props => h(WatchProposal, { ...props, ctx }) } })
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 8, render: () => h(LedgerSurface, { ctx }) })
    ctx.register({ id: 'show', area: PALETTE_AREA, data: { title: 'Show Latency', onSelect: () => window.dispatchEvent(new CustomEvent(SHOW)) } })
    ctx.register({ id: 'show-gateway', area: PALETTE_AREA, data: { title: 'Show Gateway Latency', onSelect: () => window.dispatchEvent(new CustomEvent(SHOW, { detail: { view: 'gateway' } })) } })
    const queue = spanQueue(ctx)
    const off = host.onEvent('desktop.ui_latency', event => queue.add(event.payload))
    const offTurn = host.onEvent('desktop.turn_latency', event => queue.add(event.payload))
    const timer = setInterval(queue.flush, 5000)
    const online = () => queue.flush()
    window.addEventListener('online', online)
    queue.flush()
    ctx.onDispose(() => { off?.(); offTurn?.(); clearInterval(timer); queue.dispose(); style.remove(); window.removeEventListener('online', online) })
  }
}
