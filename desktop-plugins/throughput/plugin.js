// Throughput: tokens, sessions and cards per gateway over time (direction B "Flow").
// Chip (titlebar, left of the llm-split chip; status-bar fallback): token sparkline + "56k tok/m · [cards sparkline] 1.5 cards/m · [value sparkline] +0.60 val/m". Popover: three mirrored stacked charts
// (inflow above the line, outflow below), stacked by gateway. Data: GET /v1/series?range=… on the
// local gateway (plugins/throughput/series.py): per-bucket counts, null = gateway doesn't report.
// Throttle: GET/PUT /v1/throttle (plugins/throughput/throttle.py). A slider under Tokens sets a 0-100 % level;
// its cap is the red line on the Tokens chart, and each subscription pool's runway is listed beside it.
// Budget: GET /v1/budget (plugins/throughput/budget_view.py). Under Tokens, one chart per budget pool plus a total:
// the spend measured over 7 days left of "now", core's capacity steps and planned spend right of it, with resets,
// account changes and the burst marked. PUT/DELETE /v1/throttle/burst starts or ends a burst (budget mode only).
// Budget pacing switch: PUT /v1/throttle/pacing {on}. Off = an explicit manual level the hub's publisher leaves alone
// (the slider is then a plain manual cap and there is no burst); `pacing.state` is on, off, pending or unavailable.
import * as sdk from '@hermes/plugin-sdk'
import { useQuery, useQueryClient, STATUSBAR_AREAS, PALETTE_AREA, Popover, PopoverTrigger, PopoverContent, ContextMenu, ContextMenuTrigger, ContextMenuContent, ContextMenuItem, ContextMenuCheckboxItem, ContextMenuSeparator } from '@hermes/plugin-sdk'
import { createElement as h, createElement as grafanaElement, useState, useEffect, useMemo, useRef } from 'react'

// Desktop disk plugins are single-file modules (no relative imports). All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-fleet-throughput'
export const SWEEPER_GRAFANA_UID = 'hermes-sweeper'
export function grafanaDashboardUrl(base, uid = GRAFANA_UID) {
  if (typeof base !== 'string' || !base.trim()) return null
  try {
    const url = new URL(base.trim())
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    return `${url.href.replace(/\/+$/, '')}/d/${uid}?from=now-24h`
  } catch { return null }
}

let grafanaOs
export function GrafanaLink({ uid = GRAFANA_UID, label = 'Explore in Grafana ↗' } = {}) {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let disposed = false
    Promise.resolve().then(() => globalThis.window?.hermesDesktop?.api({
      connectionId: 'local', method: 'GET', path: '/api/config'
    })).then(config => {
      if (!disposed) setUrl(grafanaDashboardUrl(config?.telemetry?.grafana_url, uid))
    }).catch(() => { if (!disposed) setUrl(null) })
    return () => { disposed = true }
  }, [uid])
  if (!url) return null
  return grafanaElement('div', { style: { marginTop: 8, fontSize: 11, color: 'var(--ui-text-secondary)' } },
    grafanaElement('a', { href: url, 'data-grafana-dashboard': uid,
      style: { textDecoration: 'underline', cursor: 'pointer' },
      onClick: async e => {
        e.preventDefault(); e.stopPropagation()
        try { setError(!await grafanaOs?.openExternal(url)) }
        catch { setError(true) }
      }
    }, label),
    error ? grafanaElement('span', { role: 'alert', style: { marginLeft: 8 } }, 'Could not open browser') : null)
}
// End Grafana link


export const POLL_MS = 30000
// Push (plugins/throughput dashboard): POST /v1/watch registers the views this window shows (5 min of interest on the
// gateway) and answers the current snapshot with the gateway's `feed` id; the gateway then pushes
// `plugin.throughput.snapshot` once a minute (after its sampler minute) with the throttle and those series. While its
// pushes arrive (the last within PUSH_TRUST_MS) nothing polls; the watch is renewed and the views re-read every
// SAFETY_MS. When pushes stop (or the gateway has no /v1/watch) the POLL_MS reads resume. Nothing runs while hidden.
export const SNAPSHOT_EVENT = 'plugin.throughput.snapshot'
export const PUSH_TRUST_MS = 120000
export const SAFETY_MS = 240000
export const REWATCH_MS = 30000
export const REQUEST_TIMEOUT_MS = 20000 // the hub answers in 0.3-10 s under load
export const STORE_KEY = 'hermes-throughput-view'
export const RANGES = ['1h', '6h', '24h', '7d']
export const UNITS = ['s', 'm', 'h']
const UNIT_S = { s: 1, m: 60, h: 3600 }
export const GROUPS = ['gateway', 'model']
export const DEFAULT_VIEW = { unit: 'm', range: '6h', cache: false, by: 'gateway' }
const PALETTE = ['#7aa2ff', '#3ddc97', '#f0a43a', '#d982f0', '#5fd4e6', '#ef7b7b', '#c9d36a', '#e8a0c8', '#a0e8c8', '#8fb0ff']
const FIXED = { ephemeral: '#9aa0aa', unattributed: '#6b7280' }
const NOREP = 'These gateways don\u2019t report this metric yet (their Board counters arrive with the core token/session counters), so they show \u201c\u2013\u201d, never 0'
const BAR = 'inline-flex h-full items-center gap-1.5 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
const TB_CHIP = 'hermes-tp-tbchip'
export const TITLEBAR_SPAN = 8 // titlebar cells (8 x 24 px; the core's span cap), left of llm-split (order 50)
export const TOGGLE_EVENT = 'hermes-toggle-throughput'
export const SHOW_EVENT = 'hermes-show-throughput'

// ── pure helpers (exported for tests) ─────────────────────────────────────

export const validSeries = (body, by = 'gateway') =>
  !!body && Array.isArray(body.gateways) && (by !== 'model' || Array.isArray(body.models)) && !!body.series && !!body.bucket_s
export const validValue = (body) =>
  !!body && Array.isArray(body.gateways) && !!body.pos && !!body.neg && Array.isArray(body.net_rate_per_min) && Array.isArray(body.ticks) && !!body.summary && !!body.bucket_s
export const validSweeper = (body) =>
  !!body && Array.isArray(body.sweeps) && !!body.actions && !!body.tokens && !!body.summary && !!body.bucket_s
export const seriesQueryKey = (range, by = 'gateway') => by === 'model' ? ['throughput', 'series', range, 'model'] : ['throughput', 'series', range]
export const valueQueryKey = (range) => ['throughput', 'value', range]
export const sweeperQueryKey = (range) => ['throughput', 'sweeper', range]
export const valueItemQueryKey = (id) => ['throughput', 'value-item', id]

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

export async function resolveFleetConnectionId(hostRef = sdk.host, win = globalThis.window) {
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

function isReadOrWatch(path, opts) {
  const method = String(opts?.method || 'GET').toUpperCase()
  return method === 'GET' || path === '/v1/watch'
}

export async function fleetRest(ctx, path, opts = {}) {
  if (opts && opts.connectionId) return ctx.rest(path, opts)
  const connId = await resolveFleetConnectionId()
  if (!connId) return ctx.rest(path, opts)
  try {
    return await ctx.rest(path, { ...opts, connectionId: connId })
  } catch (err) {
    // Never retry a state-mutating request on another gateway: a timeout/5xx may have already landed on the hub.
    if (!isReadOrWatch(path, opts)) throw err
    const status = err?.status ?? err?.statusCode
    const msg = String(err?.message || '')
    if (status === 400 || status === 409 || status === 422 || /^(400|409|422)\b/.test(msg)) throw err
    return ctx.rest(path, opts)
  }
}

// A push counts toward liveness only when it carries every view this window shows (by name: a view too big to push is
// still named in series_keys and re-read).
export const pushCovers = (p, keys) => Array.isArray(p?.series_keys) && keys.every((k) => p.series_keys.includes(k))

// One snapshot (a push, or the watch answer) into the query cache: every series view it carries, and the throttle. A
// view sent by name only (too big to push) is re-read. True when it carried anything usable.
export function applySnapshot(client, p) {
  if (!p || typeof p !== 'object') return false
  let used = false
  for (const key of Array.isArray(p.series_keys) ? p.series_keys : []) {
    const [range, by = 'gateway'] = String(key).split('|')
    if (!RANGES.includes(range) || !GROUPS.includes(by)) continue
    const body = p.series?.[key]
    if (validSeries(body, by)) { client.setQueryData(seriesQueryKey(range, by), body); used = true }
    else client.invalidateQueries({ queryKey: seriesQueryKey(range, by), exact: true })
  }
  for (const range of Array.isArray(p.value_keys) ? p.value_keys : []) {
    if (!RANGES.includes(range)) continue
    const body = p.value?.[range]
    if (validValue(body)) { client.setQueryData(valueQueryKey(range), body); used = true }
    else client.invalidateQueries({ queryKey: valueQueryKey(range), exact: true })
  }
  if (Array.isArray(p.value_keys) && p.value_keys.length) {
    client.invalidateQueries({ queryKey: ['throughput', 'value-item'] })
  }
  if (p.throttle && typeof p.throttle.percent === 'number') { client.setQueryData(['throughput', 'throttle'], p.throttle); used = true }
  return used
}

export function loadView(storage = globalThis.localStorage) {
  try {
    const v = JSON.parse(storage?.getItem(STORE_KEY) || '{}') || {}
    return {
      unit: UNITS.includes(v.unit) ? v.unit : DEFAULT_VIEW.unit,
      range: RANGES.includes(v.range) ? v.range : DEFAULT_VIEW.range,
      cache: v.cache === true,
      by: GROUPS.includes(v.by) ? v.by : DEFAULT_VIEW.by
    }
  } catch { return { ...DEFAULT_VIEW } }
}

export function saveView(view, storage = globalThis.localStorage) {
  try { storage?.setItem(STORE_KEY, JSON.stringify({ unit: view.unit, range: view.range, cache: !!view.cache, by: GROUPS.includes(view.by) ? view.by : DEFAULT_VIEW.by })) } catch {}
}

export function fmt(v) {
  if (v == null || !Number.isFinite(v)) return '\u2013'
  const a = Math.abs(v)
  if (a >= 1e9) return (v / 1e9).toFixed(a >= 1e10 ? 0 : 1) + 'B'
  if (a >= 1e6) return (v / 1e6).toFixed(a >= 1e7 ? 0 : 1) + 'M'
  if (a >= 1e3) return (v / 1e3).toFixed(a >= 1e4 ? 0 : 1) + 'k'
  if (a >= 10) return v.toFixed(0)
  if (a >= 1) return v.toFixed(1)
  if (a === 0) return '0'
  return v.toFixed(2)
}

export function fmtSigned(v) {
  if (v == null || !Number.isFinite(v)) return '\u2013'
  if (v === 0) return '0'
  return (v > 0 ? '+' : '-') + fmt(Math.abs(v))
}

export function valueRateInUnit(ratePerMin, unit) {
  if (ratePerMin == null || !Number.isFinite(ratePerMin)) return null
  return (ratePerMin * (UNIT_S[unit] || 60)) / 60
}

export function colorFor(gateways) {
  const out = {}
  let i = 0
  for (const g of gateways) out[g] = FIXED[g] || PALETTE[i++ % PALETTE.length]
  return out
}

// A per-bucket (or per-minute) count array as a rate in the chosen unit; missing stays null. `seconds` is one
// number for every bucket, or an array (the sampled seconds of each bucket; 0 sampled = missing).
export const toRate = (counts, seconds, unit) => counts.map((c, i) => {
  const s = Array.isArray(seconds) ? seconds[i] : seconds
  return c == null || !s ? null : (c * UNIT_S[unit]) / s
})

// Seconds actually sampled per bucket for a sampled metric (tokens, sessions); null = whole buckets (cards, or an
// older backend without `sampled`).
export function sampledSeconds(payload, metric, gw) {
  const s = payload?.sampled || {}
  const a = metric === 'tokens' ? (s.tokens_io?.[gw] ?? s.tokens_cache?.[gw]) : s[metric]?.[gw]
  return Array.isArray(a) ? a.map((n) => n * 60) : null
}

// Counts per bucket for one metric, or null when the gateway doesn't report it. `tokens` combines
// tokens_io with tokens_cache when cache is on (missing only if both are). Product/overhead card
// series live at top-level payload keys (`product_cards_out`, `overhead_cards_out`, …) with fallback
// to `payload.series`.
export function counts(payload, metric, gw, cache) {
  const s = payload?.series || {}
  if (metric !== 'tokens') return s[metric]?.[gw] ?? payload?.[metric]?.[gw] ?? null
  return combine(s.tokens_io?.[gw], cache ? s.tokens_cache?.[gw] : undefined)
}
export function recent(payload, metric, gw, cache) {
  const s = payload?.recent || {}
  if (metric !== 'tokens') return s[metric]?.[gw] ?? payload?.[`recent_${metric}`]?.[gw] ?? null
  return combine(s.tokens_io?.[gw], cache ? s.tokens_cache?.[gw] : undefined)
}
function combine(a, b) {
  if (!a) return b || null
  if (!b) return a
  return a.map((v, i) => (v == null && b[i] == null ? null : (v || 0) + (b[i] || 0)))
}

// Rate now = average over the last 5 min (range 1h) or 15 min (other ranges) of the sampled minutes.
export const nowWindow = (range) => (range === '1h' ? 5 : 15)
export function rateNow(payload, metric, gws, view) {
  const w = nowWindow(view.range)
  const per = new Array(w).fill(null) // summed per minute over the gateways; null = nobody sampled it
  for (const g of gws) {
    const r = recent(payload, metric, g, view.cache)
    if (!r) continue
    const s = r.slice(-w), off = w - s.length
    s.forEach((v, i) => { if (v != null) per[off + i] = (per[off + i] || 0) + v })
  }
  const sampled = per.filter((v) => v != null)
  if (!sampled.length) return null
  return (sampled.reduce((a, b) => a + b, 0) / (sampled.length * 60)) * UNIT_S[view.unit]
}

export function visibleGateways(gateways, filter) {
  return gateways.filter((g) => !filter.hidden.includes(g) && (!filter.solo || filter.solo === g))
}

// Legend click: plain = only this one (again = all); shift = toggle hidden; 'all' = reset.
export function legendClick(filter, g, shift) {
  if (g === 'all') return { solo: null, hidden: [] }
  if (shift) {
    const hidden = filter.hidden.includes(g) ? filter.hidden.filter((x) => x !== g) : [...filter.hidden, g]
    return { solo: null, hidden }
  }
  return { solo: filter.solo === g ? null : g, hidden: filter.hidden }
}

// Stacked layers (rates) for the visible gateways that report `metric`, and the per-bucket totals.
export function layers(payload, metric, gws, view) {
  const L = []
  for (const g of gws) {
    const c = counts(payload, metric, g, view.cache)
    if (c) L.push({ g, v: toRate(c, sampledSeconds(payload, metric, g) ?? payload.bucket_s, view.unit) })
  }
  const len = L[0]?.v.length ?? Math.round(((payload?.now ?? 0) - (payload?.since ?? 0)) / (payload?.bucket_s || 60))
  const total = Array.from({ length: len }, (_, i) => {
    let t = null
    for (const l of L) if (l.v[i] != null) t = (t || 0) + l.v[i]
    return t
  })
  return { layers: L, total, len }
}

export function notReporting(payload, metric, gws) {
  const key = metric === 'tokens' ? 'tokens_io' : metric
  const map = payload?.series?.[key] || payload?.[key] || {}
  return gws.filter((g) => map[g] == null)
}

export function timeLabel(t, range) {
  const d = new Date(t * 1000)
  const hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
  return range === '7d' ? d.toLocaleDateString([], { weekday: 'short' }) + ' ' + hm : hm
}

// Gateways that completed cards in the rate-now window but have no token sample in it: their tokens are unknown,
// so the token rate is not the fleet's (EC2 workers whose usage never reached the series read as `0 tok/m`).
export function unreportedBusy(payload, gws, view) {
  const w = nowWindow(view.range)
  return gws.filter((g) => {
    const done = (payload?.recent?.cards_out?.[g] || []).slice(-w).some((v) => v > 0)
    if (!done) return false
    const r = recent(payload, 'tokens', g, view.cache)
    return !r || !r.slice(-w).some((v) => v != null)
  })
}

// The chip's token text: `\u2014` when the rate is unknown (nothing sampled, or 0 while busy gateways are
// unreported), `\u2265N` when it covers only part of the busy fleet, else the rate.
export function fmtTok(n) {
  if (n.tok == null || (n.tokUnknown?.length && !(n.tok > 0))) return '\u2014'
  return (n.tokUnknown?.length ? '\u2265' : '') + fmt(n.tok)
}

export function chipNumbers(payload, view) {
  if (!payload?.gateways) return null
  const gws = payload.gateways
  const tok = rateNow(payload, 'tokens', gws, view)
  const hasProductSplit = Boolean(payload.product_cards_out)
  const cardMetric = hasProductSplit ? 'product_cards_out' : 'cards_out'
  const tokUnknown = unreportedBusy(payload, gws, view)
  const cards = rateNow(payload, cardMetric, gws, view)
  const overheadCards = payload.overhead_cards_out ? rateNow(payload, 'overhead_cards_out', gws, view) : null
  const { total } = layers(payload, 'tokens', gws, view)
  const { total: cardsTotal } = layers(payload, cardMetric, gws, view)
  const vs = payload.value_summary
  const ps = payload.product_summary
  const val = vs?.has_data && typeof vs.rate_per_min === 'number' ? valueRateInUnit(vs.rate_per_min, view.unit) : null
  const valSpark = vs?.has_data && Array.isArray(vs.spark) ? vs.spark : null
  const valPerMtok = typeof vs?.val_per_mtok === 'number' ? vs.val_per_mtok : (typeof ps?.val_per_mtok === 'number' ? ps.val_per_mtok : null)
  const overheadRatioPct = typeof ps?.overhead_ratio_pct === 'number'
    ? ps.overhead_ratio_pct
    : (typeof vs?.overhead_ratio_pct === 'number' ? vs.overhead_ratio_pct : null)
  return {
    tok, tokUnknown, cards, overheadCards, hasProductSplit,
    ceremonyRatioPct: finiteMetric(ps?.ceremony_ratio_pct ?? vs?.ceremony_ratio_pct),
    platformCardsTotal: ps?.platform_cards ?? vs?.platform_cards ?? null,
    ceremonyCardsTotal: ps?.ceremony_cards ?? vs?.ceremony_cards ?? null,
    wasteTokenSharePct: finiteMetric(vs?.waste_token_share_pct),
    spark: total.slice(-24), cardsSpark: cardsTotal.slice(-24),
    val, valSpark, valPerMtok, overheadRatioPct,
    productCardsTotal: ps?.product_cards ?? vs?.product_cards ?? null,
    overheadCardsTotal: ps?.overhead_cards ?? vs?.overhead_cards ?? null
  }
}

// ── historic efficiency, scorecard & breakdowns (pure) ────────────────────
const finiteMetric = (value) => typeof value === 'number' && Number.isFinite(value) ? value : null

// New attribution fields are fleet-wide whole-run metrics, not sampled tokens
// (and never cache tokens). Explicit null must not resurrect stale series data.
export function efficiencyMetrics(payload, valuePayload) {
  const source = valuePayload && Object.hasOwn(valuePayload, 'waste_token_share_pct') ? valuePayload : payload
  return {
    wasteTokenSharePct: finiteMetric(source?.waste_token_share_pct),
    mergedPrsPerMtok: finiteMetric(source?.merged_prs_per_mtok),
    byLane: Array.isArray(source?.by_lane) ? source.by_lane : []
  }
}

const EFF_ROLL_BUCKETS = { '1h': 15, '6h': 12, '24h': 12, '7d': 12 }

// Align valuePayload per-bucket net/pos/neg onto payload's [since, now) grid by bucket midpoint timestamp.
function alignValueBuckets(payload, valuePayload, gws, len) {
  const net = new Array(len).fill(0)
  const pos = new Array(len).fill(0)
  const neg = new Array(len).fill(0)
  if (!validValue(valuePayload) || !payload?.bucket_s) return { net, pos, neg, hasValue: false }
  const t0 = payload.since, bs = payload.bucket_s
  const vt0 = valuePayload.since, vbs = valuePayload.bucket_s
  const vlen = valuePayload.net?.length ?? valuePayload.net_rate_per_min?.length ?? 0
  let anyEvent = false
  for (let j = 0; j < vlen; j++) {
    const bt = vt0 + j * vbs
    const i = Math.floor((bt + vbs * 0.5 - t0) / bs)
    if (!(i >= 0 && i < len)) continue
    let p = 0, ng = 0
    for (const g of gws) {
      p += valuePayload.pos?.[g]?.[j] || 0
      ng += valuePayload.neg?.[g]?.[j] || 0
    }
    if (p > 0 || ng > 0) anyEvent = true
    pos[i] += p
    neg[i] += ng
    net[i] += p - ng
  }
  const hasValue = anyEvent || (valuePayload.summary?.scored_items ?? 0) > 0 || (valuePayload.summary?.gross ?? 0) > 0 || (valuePayload.summary?.lost ?? 0) > 0
  return { net, pos, neg, hasValue }
}

// Per-bucket historic efficiency series across the selected range for visible gateways:
// rolling val/Mtok, rolling product cards/Mtok, and rolling product-vs-meta signal %.
export function computeHistoricEfficiency(payload, valuePayload, gws, view) {
  if (!payload?.bucket_s) return null
  const bs = payload.bucket_s
  const t0 = payload.since
  const tokLayers = layers(payload, 'tokens', gws, view)
  const len = Math.max(tokLayers.len, 0)
  if (!len) return null
  const hasProductSplit = Boolean(payload.product_cards_out)
  const cardMetric = hasProductSplit ? 'product_cards_out' : 'cards_out'

  const tokIo = new Array(len).fill(null)
  const tokShown = new Array(len).fill(null)
  const prodOut = new Array(len).fill(0)
  const overOut = new Array(len).fill(0)

  for (const g of gws) {
    const io = payload?.series?.tokens_io?.[g]
    if (Array.isArray(io)) {
      for (let i = 0; i < Math.min(len, io.length); i++) {
        if (io[i] != null) tokIo[i] = (tokIo[i] || 0) + io[i]
      }
    }
    const sh = counts(payload, 'tokens', g, view.cache)
    if (Array.isArray(sh)) {
      for (let i = 0; i < Math.min(len, sh.length); i++) {
        if (sh[i] != null) tokShown[i] = (tokShown[i] || 0) + sh[i]
      }
    }
    const pc = counts(payload, cardMetric, g, false)
    if (Array.isArray(pc)) {
      for (let i = 0; i < Math.min(len, pc.length); i++) {
        if (pc[i] != null) prodOut[i] += pc[i]
      }
    }
    if (hasProductSplit) {
      const oc = counts(payload, 'overhead_cards_out', g, false)
      if (Array.isArray(oc)) {
        for (let i = 0; i < Math.min(len, oc.length); i++) {
          if (oc[i] != null) overOut[i] += oc[i]
        }
      }
    }
  }

  const aligned = alignValueBuckets(payload, valuePayload, gws, len)
  const winBuckets = Math.min(len, EFF_ROLL_BUCKETS[view.range] || 12)
  const valPerMtok = new Array(len).fill(null)
  const cardsPerMtok = new Array(len).fill(null)
  const productSharePct = new Array(len).fill(null)
  const metaSharePct = new Array(len).fill(null)

  let accTok = 0, accVal = 0, accProd = 0, accOver = 0, accTokPresent = 0
  for (let i = 0; i < len; i++) {
    if (tokIo[i] != null) { accTok += tokIo[i]; accTokPresent += 1 }
    accVal += aligned.net[i]
    accProd += prodOut[i]
    accOver += overOut[i]
    if (i >= winBuckets) {
      const old = i - winBuckets
      if (tokIo[old] != null) { accTok -= tokIo[old]; accTokPresent -= 1 }
      accVal -= aligned.net[old]
      accProd -= prodOut[old]
      accOver -= overOut[old]
    }
    if (accTokPresent > 0 && accTok > 0) {
      const mtok = accTok / 1e6
      if (aligned.hasValue) valPerMtok[i] = accVal / mtok
      cardsPerMtok[i] = accProd / mtok
    }
    const totCards = accProd + accOver
    if (hasProductSplit && totCards > 0) {
      productSharePct[i] = (100 * accProd) / totCards
      metaSharePct[i] = (100 * accOver) / totCards
    }
  }

  return {
    len, t0, bs, winBuckets,
    hasValue: aligned.hasValue,
    hasProductSplit,
    valPerMtok, cardsPerMtok, productSharePct, metaSharePct,
    tokIo, tokShown, prodOut, overOut,
    valNet: aligned.net, valPos: aligned.pos, valNeg: aligned.neg,
    tokRateTotal: tokLayers.total
  }
}

function pctDelta(first, second, minBase = 0.05) {
  if (first == null || second == null || !Number.isFinite(first) || !Number.isFinite(second)) return null
  if (Math.abs(first) < minBase) return null
  return ((second - first) / Math.abs(first)) * 100
}

// Whole-window scorecard metrics + half-over-half trend deltas for the selected range.
export function computeWindowScorecard(payload, valuePayload, gws, view, eff = computeHistoricEfficiency(payload, valuePayload, gws, view)) {
  if (!payload || !eff) return null
  const len = eff.len
  const bs = eff.bs
  const spanS = Math.max(len * bs, bs)
  const unfiltered = gws.length >= (payload.gateways?.length || 0)

  let totalTokIo = 0, hasTokIo = false
  let totalTokShown = 0, hasTokShown = false
  let sampledTokS = 0
  for (let i = 0; i < len; i++) {
    if (eff.tokIo[i] != null) { totalTokIo += eff.tokIo[i]; hasTokIo = true }
    if (eff.tokShown[i] != null) { totalTokShown += eff.tokShown[i]; hasTokShown = true; sampledTokS += bs }
  }
  const peakTokRate = Math.max(0, ...eff.tokRateTotal.map((v) => v || 0))
  const avgTokRate = hasTokShown && sampledTokS > 0 ? (totalTokShown / sampledTokS) * UNIT_S[view.unit] : null

  const totalProdCards = eff.prodOut.reduce((a, b) => a + b, 0)
  const totalOverCards = eff.overOut.reduce((a, b) => a + b, 0)
  const prodCardRate = (totalProdCards / spanS) * UNIT_S[view.unit]
  const totalAllCards = totalProdCards + totalOverCards
  const metaPct = eff.hasProductSplit && totalAllCards > 0 ? (100 * totalOverCards) / totalAllCards : null
  const productPct = metaPct != null ? 100 - metaPct : null

  const vs = valuePayload?.summary || null
  const totalValGross = eff.hasValue
    ? (unfiltered && typeof vs?.gross === 'number' ? vs.gross : eff.valPos.reduce((a, b) => a + b, 0))
    : null
  const totalValLost = eff.hasValue
    ? (unfiltered && typeof vs?.lost === 'number' ? vs.lost : eff.valNeg.reduce((a, b) => a + b, 0))
    : null
  const totalValNet = eff.hasValue
    ? (unfiltered && typeof vs?.net === 'number' ? vs.net : eff.valNet.reduce((a, b) => a + b, 0))
    : null
  const valRateNow = eff.hasValue && unfiltered && typeof vs?.rate_per_min === 'number'
    ? valueRateInUnit(vs.rate_per_min, view.unit)
    : (eff.hasValue ? (totalValNet / spanS) * UNIT_S[view.unit] : null)

  const valPerMtok = eff.hasValue && hasTokIo && totalTokIo > 0
    ? totalValNet / (totalTokIo / 1e6)
    : (unfiltered && typeof vs?.val_per_mtok === 'number' ? vs.val_per_mtok : null)
  const cardsPerMtok = hasTokIo && totalTokIo > 0 ? totalProdCards / (totalTokIo / 1e6) : null

  // Half-over-half comparison across [0..mid) vs [mid..len).
  const mid = Math.floor(len / 2)
  let effDeltaPct = null, prodDeltaPct = null, metaDeltaPts = null, tokDeltaPct = null
  if (mid >= 1 && len - mid >= 1) {
    const sumSlice = (arr, a, b) => {
      let s = 0, any = false
      for (let i = a; i < b; i++) if (arr[i] != null) { s += arr[i]; any = true }
      return any ? s : null
    }
    const tok1 = sumSlice(eff.tokIo, 0, mid), tok2 = sumSlice(eff.tokIo, mid, len)
    const prod1 = sumSlice(eff.prodOut, 0, mid) || 0, prod2 = sumSlice(eff.prodOut, mid, len) || 0
    const over1 = sumSlice(eff.overOut, 0, mid) || 0, over2 = sumSlice(eff.overOut, mid, len) || 0
    const val1 = eff.valNet.slice(0, mid).reduce((a, b) => a + b, 0)
    const val2 = eff.valNet.slice(mid, len).reduce((a, b) => a + b, 0)

    if (eff.hasValue && tok1 > 0 && tok2 > 0) {
      effDeltaPct = pctDelta(val1 / (tok1 / 1e6), val2 / (tok2 / 1e6), 0.05)
    } else if (tok1 > 0 && tok2 > 0) {
      effDeltaPct = pctDelta(prod1 / (tok1 / 1e6), prod2 / (tok2 / 1e6), 0.05)
    }
    if (prod1 >= 1) prodDeltaPct = pctDelta(prod1, prod2, 1)
    if (eff.hasProductSplit && (prod1 + over1) > 0 && (prod2 + over2) > 0) {
      metaDeltaPts = (100 * over2) / (prod2 + over2) - (100 * over1) / (prod1 + over1)
    }
    if (tok1 > 0 && tok2 != null) tokDeltaPct = pctDelta(tok1, tok2, 1)
  }

  return {
    range: view.range,
    unit: view.unit,
    hasValue: eff.hasValue,
    hasProductSplit: eff.hasProductSplit,
    totalTokIo: hasTokIo ? totalTokIo : null,
    totalTokShown: hasTokShown ? totalTokShown : null,
    avgTokRate,
    peakTokRate,
    totalProdCards,
    totalOverCards,
    prodCardRate,
    metaPct,
    productPct,
    totalValNet,
    totalValGross,
    totalValLost,
    valRateNow,
    valPerMtok,
    cardsPerMtok,
    wasteTokenSharePct: unfiltered ? efficiencyMetrics(payload, valuePayload).wasteTokenSharePct : null,
    mergedPrsPerMtok: unfiltered ? efficiencyMetrics(payload, valuePayload).mergedPrsPerMtok : null,
    scoredItems: unfiltered ? (vs?.scored_items ?? null) : null,
    avgScore: unfiltered ? (vs?.avg_score ?? null) : null,
    effDeltaPct,
    prodDeltaPct,
    metaDeltaPts,
    tokDeltaPct
  }
}

// Per-gateway efficiency & throughput summary for the Breakdowns tab.
export function computeGatewayBreakdown(payload, valuePayload, view) {
  if (!payload?.gateways?.length) return []
  const hasProductSplit = Boolean(payload.product_cards_out)
  const cardMetric = hasProductSplit ? 'product_cards_out' : 'cards_out'
  const hasValue = validValue(valuePayload)
  const rows = payload.gateways.map((gw) => {
    const ioArr = payload?.series?.tokens_io?.[gw]
    const shownArr = counts(payload, 'tokens', gw, view.cache)
    const tokIo = Array.isArray(ioArr) && ioArr.some((v) => v != null) ? ioArr.reduce((a, b) => a + (b || 0), 0) : null
    const tokens = Array.isArray(shownArr) && shownArr.some((v) => v != null) ? shownArr.reduce((a, b) => a + (b || 0), 0) : null
    const prodArr = counts(payload, cardMetric, gw, false)
    const prodCards = Array.isArray(prodArr) ? prodArr.reduce((a, b) => a + (b || 0), 0) : 0
    const overArr = hasProductSplit ? counts(payload, 'overhead_cards_out', gw, false) : null
    const overCards = Array.isArray(overArr) ? overArr.reduce((a, b) => a + (b || 0), 0) : 0
    const metaPct = hasProductSplit && (prodCards + overCards) > 0 ? (100 * overCards) / (prodCards + overCards) : null
    let netValue = null
    if (hasValue) {
      const p = valuePayload.pos?.[gw]
      const ng = valuePayload.neg?.[gw]
      if (Array.isArray(p) || Array.isArray(ng)) {
        const pSum = Array.isArray(p) ? p.reduce((a, b) => a + (b || 0), 0) : 0
        const nSum = Array.isArray(ng) ? ng.reduce((a, b) => a + (b || 0), 0) : 0
        netValue = pSum - nSum
      }
    }
    const valPerMtok = netValue != null && tokIo != null && tokIo > 0 ? netValue / (tokIo / 1e6) : null
    const cardsPerMtok = tokIo != null && tokIo > 0 ? prodCards / (tokIo / 1e6) : null
    return { gw, tokens, tokIo, prodCards, overCards, metaPct, netValue, valPerMtok, cardsPerMtok }
  })
  const fleetTok = rows.reduce((a, r) => a + (r.tokens || 0), 0)
  for (const r of rows) {
    r.tokenSharePct = fleetTok > 0 && r.tokens != null ? (100 * r.tokens) / fleetTok : 0
  }
  return rows.sort((a, b) => ((b.tokens ?? -1) - (a.tokens ?? -1)) || (b.prodCards - a.prodCards) || a.gw.localeCompare(b.gw))
}

// Per-model token spend summary for the Breakdowns tab.
export function computeModelBreakdown(modelPayload, view) {
  if (!modelPayload?.models?.length) return []
  const bs = modelPayload.bucket_s || 60
  const rows = modelPayload.models.map((model) => {
    const arr = counts(modelPayload, 'tokens', model, view.cache)
    const tokens = Array.isArray(arr) && arr.some((v) => v != null) ? arr.reduce((a, b) => a + (b || 0), 0) : 0
    const sec = sampledSeconds(modelPayload, 'tokens', model) ?? bs
    const rates = Array.isArray(arr) ? toRate(arr, sec, view.unit) : []
    const validRates = rates.filter((v) => v != null)
    const avgRate = validRates.length ? validRates.reduce((a, b) => a + b, 0) / validRates.length : 0
    const peakRate = validRates.length ? Math.max(...validRates) : 0
    return { model, tokens, avgRate, peakRate }
  })
  const total = rows.reduce((a, r) => a + r.tokens, 0)
  for (const r of rows) r.sharePct = total > 0 ? (100 * r.tokens) / total : 0
  return rows.sort((a, b) => b.tokens - a.tokens || a.model.localeCompare(b.model))
}

// Status badge shown on the Controls tab when pacing, burst, or pool health needs attention.
export function controlsBadge(throttle, now = Date.now() / 1000) {
  if (!throttle) return null
  if (throttle.burst?.active && (!throttle.burst.until || throttle.burst.until > now)) {
    return { text: `Raise ${fmtFactor(throttle.burst.factor)}`, tone: 'pos' }
  }
  const pools = throttle.pools || []
  const states = pools.map((p) => accountRow(p, throttle, now))
  const held = states.find((r) => r.state === 'used' || r.state === 'held')
  if (held) return { text: `${held.name} held`, tone: 'neg' }
  const t = tiles(throttle, 'm')
  if (t.state === 'holding') return { text: 'Holding', tone: 'neg' }
  if (t.state === 'at') return { text: 'At limit', tone: 'warn' }
  const tight = states.find((r) => r.state === 'tight' || r.state === 'paced')
  if (tight) return { text: `${tight.name} tight`, tone: 'warn' }
  const choice = limitChoice(throttle)
  if (choice === 'budget') return { text: 'Budget', tone: 'neutral' }
  if (choice === 'limit') return { text: 'Limit', tone: 'neutral' }
  return null
}

// ── throttle + runway (pure) ──────────────────────────────────────────────

export const THROTTLE_RED = '#ef4444'
const POOL_NAMES = { anthropic: 'Claude', 'openai-codex': 'GPT', 'xai-oauth': 'Grok' }

// The cap as a rate in the chosen unit; null = no cap (0 %, or no 24-hour peak to scale yet).
export function capRate(throttle, unit) {
  const c = throttle?.cap_per_s
  return c == null || !Number.isFinite(c) ? null : c * UNIT_S[unit]
}

export function fmtDuration(s) {
  if (s == null || !Number.isFinite(s) || s < 0) return '\u2013'
  if (s >= 2 * 86400) return (s / 86400).toFixed(1) + ' d'
  if (s >= 2 * 3600) return (s / 3600).toFixed(1) + ' h'
  return Math.max(1, Math.round(s / 60)) + ' min'
}

// The fleet's burn slows by cap/rate when the cap is under the measured rate; 0 = paused, 1 = unchanged.
export function burnScale(throttle) {
  const cap = throttle?.cap_per_s, rate = throttle?.rate_per_s
  if (cap == null) return 1
  if (cap <= 0) return 0
  return rate != null && rate > cap ? cap / rate : 1
}

// Where the level applies: the whole fleet through the hub link (with how many running gateways have acknowledged
// the current setting), or this gateway alone on a host without the link.
export function scopeText(throttle) {
  if (!throttle) return ''
  if (!throttle.fleet) return throttle.scope ? `applies to ${throttle.scope} only` : ''
  const all = throttle.gateways || []
  if (throttle.set_at == null || !all.length) return 'applies to all gateways'
  return `applies to all gateways \u00b7 ${all.filter((g) => g.seen).length} of ${all.length} have this level`
}

export function scopeTitle(throttle) {
  if (!throttle?.fleet) return 'The level applies only to this gateway; legacy fleet propagation is retired.'
  const waiting = (throttle.gateways || []).filter((g) => !g.seen).map((g) => g.name)
  const by = throttle.set_by ? `Set on ${throttle.set_by}. ` : ''
  const lag = 'A new level reaches each gateway through the hub link within a few minutes.'
  return `${by}${lag}${waiting.length && throttle.set_at != null ? ` Not acknowledged yet: ${waiting.join(', ')}.` : ''}`
}

// ── budget pacing switch (pure) ───────────────────────────────────────────

// The switch's state from the payload's `pacing` (null on an older backend without the switch).
export const pacingState = (throttle) => {
  const s = throttle?.pacing?.state
  return ['on', 'off', 'pending', 'unavailable'].includes(s) ? s : null
}
export const pacingIsOff = (throttle) => pacingState(throttle) === 'off'

// ── token tiles (pure) ────────────────────────────────────────────────────

// What a person chose: `budget` (the subscription budget alone), `limit` (a number of their own, 0 included) or
// `no_limit` (nothing: budget pacing off and no cap). From the payload's level, budget pacing switch and own cap.
export const budgetOffered = (throttle) => showPacing(throttle)
export function limitChoice(throttle) {
  if (!throttle) return null
  if ((throttle.percent ?? 0) >= 100) return 'limit'
  const own = typeof throttle.user_cap_per_s === 'number' ? throttle.user_cap_per_s : null
  if (pacingIsOff(throttle)) return own != null || typeof throttle.cap_per_s === 'number' ? 'limit' : 'no_limit'
  if (own != null) return 'limit'
  if (budgetOffered(throttle)) return 'budget'
  return typeof throttle.cap_per_s === 'number' ? 'limit' : 'no_limit'
}

export const CHOICE_LABEL = { budget: 'subscription budget', limit: 'your limit', no_limit: 'no limit' }

// The three tiles' numbers. `state`: unlimited | under | at | holding.
export function tiles(throttle, unit) {
  const choice = limitChoice(throttle)
  const rate = throttle?.rate_per_s == null ? null : throttle.rate_per_s * UNIT_S[unit]
  const cap = capRate(throttle, unit)
  const holding = (throttle?.percent ?? 0) >= 100 || cap === 0
  const state = holding ? 'holding' : cap == null ? 'unlimited' : rate != null && rate > cap ? 'at' : 'under'
  const f = burstFactor(throttle)
  const ps = pacingState(throttle)
  const limitNote = state === 'holding' ? 'every call held' : state === 'at' ? 'at the limit, calls queue'
    : choice === 'budget' && ps === 'pending' ? 'budget starting (a few minutes)'
      : choice === 'budget' && ps === 'unavailable' ? 'no hub is publishing a budget'
        : state === 'unlimited' ? 'nothing limits spend' : 'under the limit'
  const g = throttle?.slot_gate
  const slots = !g ? null : g.allowed == null
    ? { big: typeof g.running === 'number' ? String(g.running) : '–', of: null, note: 'running here · no slot limit' }
    : { big: typeof g.running === 'number' ? String(g.running) : '–', of: String(g.allowed), note: 'running · open on this gateway' }
  return {
    choice, state, rate, cap, slots,
    limitLabel: `Limit · ${CHOICE_LABEL[choice] || 'none'}${f > 1 ? ` · raised ${fmtFactor(f)}` : ''}`,
    limitBig: holding ? '0' : cap == null ? (choice === 'budget' && ps === 'pending' ? '\u2026' : 'None') : fmt(cap), limitNote
  }
}

// One subscription row: one block per account (filled = still usable), how long what is left lasts, a state.
// `state`: ok | tight (runs out before the next refill) | paced (quota pacing starts fewer cards) | held (quota pacing
// holds card starts; chats still run) | used (every account has used its week). The runway is scaled by the
// fleet-wide limit/rate ratio: an estimate, the limit is not split per pool.
export function accountRow(pool, throttle, now = Date.now() / 1000) {
  const name = POOL_NAMES[pool.provider] || pool.provider
  const total = typeof pool.accounts === 'number' ? pool.accounts : null
  const usable = total == null ? null : Math.max(0, total - (pool.exhausted ?? 0))
  const scale = burnScale(throttle)
  const runway = pool.runway_s == null || scale === 0 ? null : pool.runway_s / scale
  const left = pool.runway_s == null ? 'idle' : scale === 0 ? 'paused' : fmtDuration(runway)
  let state = 'ok'
  if (usable === 0) state = 'used'
  else if (pool.pacing === 'held') state = 'held'
  else if (runway != null && pool.next_reset_at && runway < pool.next_reset_at - now) state = 'tight'
  else if (pool.pacing === 'paced') state = 'paced'
  const why = { used: 'every account has used its week', held: 'quota pacing holds card starts; chats still run',
    tight: 'runs out before the next refill', paced: 'quota pacing starts fewer cards', ok: null }[state]
  const refill = pool.next_reset_at ? `next refill ${timeLabel(pool.next_reset_at, '7d')}` : null
  const text = total == null ? left : `${usable} of ${total} · ${left}`
  const title = [`${name}: ${state === 'ok' ? 'ok' : why}`, total == null ? null : `${usable} of ${total} accounts usable`,
    pool.runway_s == null ? 'not in use' : `lasts ${left} at ${scale < 1 ? 'the limit' : 'this pace'}`, refill].filter(Boolean).join('\n')
  return { provider: pool.provider, name, total, usable, text, state, title }
}

// Thousands of tokens per minute typed in the limit field: '150' or '150k' = 150 000, '1.5m' = 1 500 000; undefined
// for anything else.
export function parseLimitK(raw) {
  const m = String(raw ?? '').trim().toLowerCase().match(/^([0-9]+(?:\.[0-9]+)?)\s*([km]?)$/)
  return m ? Number(m[1]) * (m[2] === 'm' ? 1e6 : 1e3) : undefined
}

// ── budget chart + burst (pure) ───────────────────────────────────────────

export const BURST_FACTORS = [1.5, 2, 3]
export const BURST_HOURS = [0.5, 1, 2, 4]
export const DEFAULT_BURST = { factor: 2, hours: 1 }
// The Desktop theme's own colours (light and dark each define them), with fallbacks that keep at least 3:1 against
// a white or a near-black background for a host without them. Capacity is a darker green than the chip's, which is
// too faint on white.
export const BUDGET_COLORS = {
  spent: 'var(--ui-blue, #3b82f6)', capacity: 'var(--ui-green, #1f8a65)', reset: 'var(--ui-green, #1f8a65)',
  reset_early: 'var(--ui-orange, #d9822b)', account_added: 'var(--ui-purple, #8b6fd6)',
  account_removed: 'var(--ui-text-tertiary, #8a909c)', burst_start: 'var(--ui-red, #dc3545)', burst_end: 'var(--ui-red, #dc3545)'
}
const MARK_LABEL = {
  reset: 'refill', reset_early: 'early refill', account_added: 'account added', account_removed: 'account removed',
  burst_start: 'raise starts', burst_end: 'raise ends'
}
export const poolName = (p) => (p == null ? 'All pools' : POOL_NAMES[p] || p)
export const fmtFactor = (f) => `${f}\u00d7`
export const fmtHours = (h) => (h < 1 ? `${Math.round(h * 60)} min` : `${h} h`)

// The factor a burst multiplies the budget caps by right now (1 = none). The server's budget says which burst is in
// force; a payload without it falls back to the burst's own `active`.
export function burstFactor(throttle) {
  const f = throttle?.budget?.burst_factor
  if (typeof f === 'number' && Number.isFinite(f)) return f
  const b = throttle?.burst
  return b?.active && typeof b.factor === 'number' ? b.factor : 1
}

// "Burst 2× · 42 min left"; null without a running burst.
export function burstText(burst, now) {
  if (!burst || !(burst.until > now)) return null
  return `Raised ${fmtFactor(burst.factor)} \u00b7 ${fmtDuration(burst.until - now)} left`
}

// One pool's cost of a `factor` x burst (budget_view.project): `{text, warn, warn5h}`. `warn`: the pool would hit
// its reserve before the burst ends; `warn5h`: the burst rate is above the pool's 5-hour cap (core's rate_cap_5h).
export function projectionText(provider, pr, factor = null) {
  const name = poolName(provider)
  if (!pr || pr.rate_now == null) return { text: `${name}: rate unknown, the raise cannot be costed`, warn: null, warn5h: null }
  if (pr.rate_now <= 0) return { text: `${name}: planned at 0 tok/s (at reserve or idle), a raise adds nothing`, warn: null, warn5h: null }
  const text = `${name}: runs out ~${fmtDuration(pr.earlier_s)} earlier at today\u2019s rate \u00b7 after the raise the planner slows to ${fmt(pr.rate_after)} tok/s (now ${fmt(pr.rate_now)})`
  const warn = pr.exhausts_during_burst_at == null ? null
    : `${name} would hit its reserve during the raise, at ${timeLabel(pr.exhausts_during_burst_at, '7d')}`
  const warn5h = !pr.exceeds_5h_cap ? null
    : `${name} would run over its 5-hour cap (${fmt(pr.rate_cap_5h)} tok/s${factor ? ` against ${fmt(factor * pr.rate_now)} tok/s` : ''}): accounts reach their 5-hour reserve and wait for the window to reset`
  return { text, warn, warn5h }
}

// A step curve's value at t: the last point at or before t (the first point before the curve starts).
function stepAt(points, t) {
  let v = points.length ? points[0][1] : 0
  for (const p of points) { if (p[0] <= t) v = p[1]; else break }
  return v
}
// A piecewise-linear curve's value at t, held flat beyond its ends.
function lineAt(points, t) {
  if (!points.length) return 0
  if (t <= points[0][0]) return points[0][1]
  for (let i = 1; i < points.length; i++) {
    const [t1, v1] = points[i], [t0, v0] = points[i - 1]
    if (t <= t1) return t1 === t0 ? v1 : v0 + ((v1 - v0) * (t - t0)) / (t1 - t0)
  }
  return points[points.length - 1][1]
}

// What one budget chart draws, in epoch seconds and tokens. `pool` null = the total of every budget pool.
// History: the measured cumulative spend from 7 days ago (0) to now. Forward: core's curve (capacity steps and the
// planned cumulative spend from its computed_at), lifted by the spend so far so both continue the history line.
// Marks: v2 events, the curve's future resets, and the burst (running, or `preview` = {factor, hours} from now).
export function chartSeries(budget, pool, { burst = null, preview = null, now = budget?.now } = {}) {
  const pools = pool == null ? Object.keys(budget?.pools || {}) : [pool]
  const h = budget?.history || {}
  const hp = h.providers || {}
  const hist = []
  if (Array.isArray(h.t) && h.t.length) {
    hist.push([h.since ?? h.t[0], 0])
    h.t.forEach((t0, i) => {
      let v = 0
      for (const p of pools) v += hp[p]?.cumulative?.[i] || 0
      hist.push([Math.min(t0 + (h.bucket_s || 3600), h.until ?? Infinity), v])
    })
  }
  const base = hist.length ? hist[hist.length - 1][1] : 0
  const curves = pools.map((p) => (budget?.curve?.[p] || []).filter((pt) => Array.isArray(pt) && pt.length === 3))
  const times = [...new Set(curves.flatMap((c) => c.map((pt) => pt[0])))].sort((a, b) => a - b)
  const capOf = curves.map((c) => c.map((pt) => [pt[0], pt[1]]))
  const planOf = curves.map((c) => c.map((pt) => [pt[0], pt[2]]))
  const cap = times.map((t) => [t, base + capOf.reduce((s, c) => s + (c.length ? stepAt(c, t) : 0), 0)])
  const plan = times.map((t) => [t, base + planOf.reduce((s, c) => s + lineAt(c, t), 0)])
  const x0 = h.since ?? now - 7 * 86400
  const x1 = Math.max(times.length ? times[times.length - 1] : now + 86400, now + 3600)
  const marks = []
  for (const e of budget?.events || []) {
    if (pools.includes(e.provider) && e.ts >= x0 && e.ts <= x1 && MARK_LABEL[e.type]) {
      marks.push({ t: e.ts, type: e.type, label: `${poolName(e.provider)} ${MARK_LABEL[e.type]}${e.kind === 'five_hour' ? ' (5 h window)' : ''}` })
    }
  }
  for (let i = 1; i < cap.length; i++) {
    if (cap[i][1] > cap[i - 1][1] + 1e-6 && cap[i][0] > now) marks.push({ t: cap[i][0], type: 'reset', label: 'weekly refill (planned)' })
  }
  const running = burst && burst.until > now
  const span = running ? [burst.set_at ?? now, burst.until] : preview ? [now, now + preview.hours * 3600] : null
  if (span) {
    marks.push({ t: span[0], type: 'burst_start', label: MARK_LABEL.burst_start, preview: !running })
    marks.push({ t: span[1], type: 'burst_end', label: MARK_LABEL.burst_end, preview: !running })
  }
  const ymax = Math.max(1, ...hist.map((p) => p[1]), ...cap.map((p) => p[1]), ...plan.map((p) => p[1]))
  return { x0, x1, now, hist, cap, plan, marks, burst: span, base, ymax }
}

// ── components ────────────────────────────────────────────────────────────

function Spark({ values, w = 34, h: H = 14, kind = 'tokens', className = '' }) {
  const v = values.map((x) => x || 0)
  const mn = Math.min(...v, 0)
  const mx = Math.max(...v, 1e-9)
  const span = Math.max(mx - mn, 1e-9)
  const pts = v.map((x, i) => `${((i / Math.max(v.length - 1, 1)) * w).toFixed(1)},${(H - 1 - ((x - mn) / span) * (H - 2)).toFixed(1)}`).join(' ')
  return h('svg', { width: w, height: H, viewBox: `0 0 ${w} ${H}`, 'aria-hidden': true, 'data-spark': kind, className: `hermes-tp-spark${className ? ' ' + className : ''}` },
    h('polyline', { points: pts, fill: 'none', stroke: 'currentColor', strokeWidth: 1.4 }))
}

function Seg({ value, options, onPick, onHover, label, render = (o) => o }) {
  return h('div', { className: 'hermes-tp-seg', role: 'group', 'aria-label': label },
    options.map((o) => h('button', {
      key: String(o), type: 'button', className: o === value ? 'is-on' : '', 'aria-pressed': o === value,
      onClick: () => onPick(o), onPointerEnter: onHover ? () => onHover(o) : undefined
    }, render(o))))
}

const W = 620
function Chart({ id, title, up, down, upLabel, downLabel, payload, view, gws, colors, cap = null, overheadMetric = null, overheadSummary = null, syncIdx = null, onSyncIdx = null, headerRight = null, children = null }) {
  const [hover, setHover] = useState(null)
  const U = layers(payload, up, gws, view)
  const D = down ? layers(payload, down, gws, view) : null
  const O = overheadMetric ? layers(payload, overheadMetric, gws, view) : null
  const H = down ? 116 : 96
  const mid = down ? H * 0.55 : H - 14
  const len = Math.max(U.len, D?.len ?? 0, 2)
  const mx = Math.max(...U.total.map((x) => x || 0), ...(D ? D.total.map((x) => x || 0) : [0]), 1e-9)
  // The throttle cap: a red line at its rate, pinned to the top edge (with an arrow) when it is above the chart.
  const capY = cap == null ? null : mid - (Math.min(cap, mx) / mx) * (mid - 4)
  const x = (i) => (i / (len - 1)) * W
  const yu = (v) => mid - (v / mx) * (mid - 4)
  const yd = (v) => mid + (v / mx) * (H - mid - 14)
  const paths = []
  const stack = (L, y, opacity, side) => {
    let base = new Array(len).fill(0)
    for (const l of L) {
      const top = base.map((b, i) => b + (l.v[i] || 0))
      const d = 'M' + top.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join('L') + 'L' +
        base.map((_, j) => `${x(len - 1 - j).toFixed(1)},${y(base[len - 1 - j]).toFixed(1)}`).join('L') + 'Z'
      paths.push(h('path', { key: side + l.g, d, fill: colors[l.g], fillOpacity: opacity, 'data-gw': l.g, 'data-side': side }))
      base = top
    }
  }
  stack(U.layers, yu, 0.82, 'up')
  if (D) stack(D.layers, yd, 0.45, 'down')
  const peak = (t) => fmt(Math.max(...t.map((v) => v || 0), 0))
  const t0 = payload.since, bs = payload.bucket_s
  const ticks = [0, Math.floor(len / 2), len - 1]
  const nowUp = rateNow(payload, up, gws, view)
  const nowDown = down ? rateNow(payload, down, gws, view) : null
  const missing = notReporting(payload, up, gws)
  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (!r.width) return
    const i = Math.round(((e.clientX - r.left) / r.width) * (len - 1))
    // Open upward when the plot sits in the lower half of the window, so a long list stays on screen.
    const vh = typeof window === 'undefined' ? 0 : window.innerHeight || 0
    const upDir = vh > 0 && r.top + r.height / 2 > vh / 2
    if (i >= 0 && i < len) {
      setHover({ i, px: e.clientX - r.left, w: r.width, up: upDir })
      onSyncIdx?.(i)
    } else {
      setHover(null)
      onSyncIdx?.(null)
    }
  }
  const onLeave = () => { setHover(null); onSyncIdx?.(null) }
  const activeIdx = hover ? hover.i : (syncIdx != null && syncIdx >= 0 && syncIdx < len ? syncIdx : null)
  const tipRows = (L, i) => {
    const rows = L.layers.filter((l) => l.v[i] > 0).sort((a, b) => b.v[i] - a.v[i])
      .map((l) => h('div', { key: l.g, className: 'hermes-tp-tiprow' },
        h('span', { className: 'hermes-tp-sw', style: { background: colors[l.g] } }), h('span', null, l.g),
        h('span', { className: 'hermes-tp-num' }, fmt(l.v[i]))))
    const gaps = L.layers.filter((l) => l.v[i] == null).map((l) => l.g)
    const silent = missing.filter((g) => gws.includes(g))
    if (gaps.length || silent.length) {
      rows.push(h('div', { key: '_missing', className: 'hermes-tp-tiprow is-missing' },
        h('span', null, [...gaps, ...silent].join(', ')), h('span', { className: 'hermes-tp-num' }, '\u2013')))
    }
    return rows
  }
  return h('section', { className: 'hermes-tp-chart hermes-tp-card', 'data-chart': id },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, title),
      h('span', { className: 'hermes-tp-now' },
        h('span', { className: 'hermes-tp-big', 'data-now': up }, fmt(nowUp)),
        h('span', { className: 'hermes-tp-lbl' }, `${upLabel}/${view.unit}`)),
      down ? h('span', { className: 'hermes-tp-now' },
        h('span', { className: 'hermes-tp-big is-down', 'data-now': down }, fmt(nowDown)),
        h('span', { className: 'hermes-tp-lbl' }, `${downLabel}/${view.unit}`)) : null,
      overheadSummary && typeof overheadSummary.overhead_ratio_pct === 'number'
        ? h('span', {
            className: `hermes-tp-ovbadge${overheadSummary.overhead_ratio_pct >= 75 ? ' is-warn' : ''}`,
            'data-cards-overhead': '',
            title: `Hermes/meta overhead excluded from headline product cards (${overheadSummary.overhead_cards ?? 0} overhead, ${overheadSummary.product_cards ?? 0} product)`
          }, `meta ${Math.round(overheadSummary.overhead_ratio_pct)}% (${overheadSummary.overhead_cards ?? 0} ov / ${overheadSummary.product_cards ?? 0} prod)`)
        : null,
      headerRight ? h('span', { className: 'hermes-tp-chead-right' }, headerRight) : null,
      missing.length ? h('span', {
        className: 'hermes-tp-info', tabIndex: 0, role: 'note', 'data-tip': `Not reported by ${missing.join(', ')}. ${NOREP}.`,
        'aria-label': `Not reported by ${missing.join(', ')}`
      }, 'i') : null),
    h('div', { className: 'hermes-tp-plot', onMouseMove: onMove, onMouseLeave: onLeave },
      h('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', height: H, width: '100%', role: 'img', 'aria-label': title },
        h('line', { x1: 0, x2: W, y1: yu(mx * 0.5), y2: yu(mx * 0.5), className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: mid, y2: mid, stroke: 'var(--ui-stroke-secondary, #2a2f39)' }),
        paths,
        capY == null ? null : h('line', { 'data-cap': String(cap), x1: 0, x2: W, y1: capY, y2: capY, stroke: THROTTLE_RED, strokeWidth: 1.2, vectorEffect: 'non-scaling-stroke' }),
        capY == null ? null : h('text', { x: W - 2, y: Math.max(capY - 3, 9), textAnchor: 'end', className: 'hermes-tp-axis hermes-tp-capl' }, `limit ${fmt(cap)}/${view.unit}${cap > mx ? ' \u2191' : ''}`),
        h('text', { x: 2, y: 11, className: 'hermes-tp-axis' }, `${upLabel} \u2191 peak ${peak(U.total)}`),
        D ? h('text', { x: 2, y: H - 16, className: 'hermes-tp-axis' }, `${downLabel} \u2193 peak ${peak(D.total)}`) : null,
        activeIdx != null ? h('line', { x1: x(activeIdx), x2: x(activeIdx), y1: 0, y2: H - 12, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 0.9, strokeDasharray: hover ? undefined : '2 2' }) : null),
      h('div', { className: 'hermes-tp-ticks' }, ticks.map((i, idx) => h('span', { key: idx }, timeLabel(t0 + i * bs, view.range)))),
      hover ? h('div', {
        className: 'hermes-tp-tip', role: 'tooltip',
        style: {
          ...(hover.px > hover.w / 2 ? { right: `${hover.w - hover.px + 10}px` } : { left: `${hover.px + 10}px` }),
          ...(hover.up ? { bottom: '16px' } : { top: '4px' })
        }
      },
        h('div', { className: 'hermes-tp-tiptime' }, `${timeLabel(t0 + hover.i * bs, view.range)} \u00b7 per ${view.unit}`),
        h('div', { className: 'hermes-tp-tiphead' }, `${upLabel} ${fmt(U.total[hover.i])}`), tipRows(U, hover.i),
        D ? h('div', { className: 'hermes-tp-tiphead is-down' }, `${downLabel} ${fmt(D.total[hover.i])}`) : null,
        D ? tipRows(D, hover.i) : null,
        O && O.total[hover.i] != null ? h('div', { className: 'hermes-tp-tiphead is-down hermes-tp-tipov', 'data-tip-overhead': '' }, `meta overhead ${fmt(O.total[hover.i])}`) : null,
        O && O.total[hover.i] > 0 ? tipRows(O, hover.i) : null) : null),
    children)
}

function fmtTrendPct(pct) {
  if (pct == null || !Number.isFinite(pct)) return null
  const r = Math.round(pct)
  if (r === 0) return { text: '0%', tone: 'neutral' }
  const capped = Math.abs(r) > 999 ? (r > 0 ? '>999%' : '<-999%') : `${r > 0 ? '+' : ''}${r}%`
  return { text: `${r > 0 ? '\u2191' : '\u2193'} ${capped}`, tone: r > 0 ? 'pos' : 'neg' }
}

// Historic Window Scorecard: 4 high-signal KPIs summarizing the entire selected range (1h / 6h / 24h / 7d).
export function Scorecard({ scorecard }) {
  if (!scorecard) return null
  const sc = scorecard
  const effPrimary = sc.hasValue && sc.valPerMtok != null ? fmtSigned(sc.valPerMtok) : fmt(sc.cardsPerMtok)
  const effUnit = sc.hasValue && sc.valPerMtok != null ? 'val/Mtok' : 'cards/Mtok'
  const effTone = sc.hasValue && sc.valPerMtok != null ? (sc.valPerMtok > 0 ? 'is-pos' : sc.valPerMtok < 0 ? 'is-neg' : '') : ''
  const effTrend = fmtTrendPct(sc.effDeltaPct)
  const prodTrend = fmtTrendPct(sc.prodDeltaPct)
  const trendTitle = `2nd half vs 1st half of ${sc.range} window`

  return h('section', { className: 'hermes-tp-scorecard', 'data-slot': 'scorecard', 'aria-label': `System summary (${sc.range})` },
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'efficiency' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, `Efficiency · ${sc.range}`),
        effTrend ? h('span', { className: `hermes-tp-trend is-${effTrend.tone}`, title: trendTitle, 'data-trend': 'efficiency' }, effTrend.text) : null),
      h('div', { className: `hermes-tp-kpi-val ${effTone}`.trim() },
        effPrimary,
        h('span', { className: 'hermes-tp-kpi-unit' }, ` ${effUnit}`)),
      h('div', { className: 'hermes-tp-kpi-sub' },
        sc.hasValue && sc.cardsPerMtok != null ? `${fmt(sc.cardsPerMtok)} prod cards / Mtok` : 'product cards per 1M tok')),
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'waste' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, 'Waste Token Share %'),
        h('span', { className: 'is-pos', title: 'Lower is better' }, '↓')),
      h('div', { className: 'hermes-tp-kpi-val' }, sc.wasteTokenSharePct == null ? '\u2013' : `${fmt(sc.wasteTokenSharePct)}%`),
      h('div', { className: 'hermes-tp-kpi-sub' }, `Fleet · ${sc.range} · in+out only`)),
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'merged-prs' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, 'Merged PRs / Mtok'),
        h('span', { className: 'is-pos', title: 'Higher is better' }, '↑')),
      h('div', { className: 'hermes-tp-kpi-val' }, sc.mergedPrsPerMtok == null ? '\u2013' : fmt(sc.mergedPrsPerMtok)),
      h('div', { className: 'hermes-tp-kpi-sub' }, `Fleet · ${sc.range} · non-reverted`)),
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'value' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, `Net Value · ${sc.range}`),
        sc.hasValue ? h('span', { className: 'hermes-tp-kpi-split' },
          h('span', { className: 'is-pos' }, `+${fmt(sc.totalValGross)}`),
          '/',
          h('span', { className: 'is-neg' }, `-${fmt(sc.totalValLost)}`)) : null),
      h('div', { className: `hermes-tp-kpi-val ${sc.totalValNet == null ? '' : sc.totalValNet > 0 ? 'is-pos' : sc.totalValNet < 0 ? 'is-neg' : ''}`.trim() },
        sc.hasValue ? fmtSigned(sc.totalValNet) : '\u2013',
        sc.hasValue ? h('span', { className: 'hermes-tp-kpi-unit' }, ' val') : null),
      h('div', { className: 'hermes-tp-kpi-sub' },
        sc.hasValue
          ? `${fmtSigned(sc.valRateNow)}/${sc.unit} now${sc.scoredItems != null ? ` · ${sc.scoredItems} scored` : ''}`
          : 'no value events in window')),
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'output' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, sc.hasProductSplit ? `Product Output · ${sc.range}` : `Cards Done · ${sc.range}`),
        prodTrend ? h('span', { className: `hermes-tp-trend is-${prodTrend.tone}`, title: trendTitle, 'data-trend': 'output' }, prodTrend.text) : null),
      h('div', { className: 'hermes-tp-kpi-val' },
        fmt(sc.totalProdCards),
        h('span', { className: 'hermes-tp-kpi-unit' }, ` (${fmt(sc.prodCardRate)}/${sc.unit})`)),
      h('div', { className: `hermes-tp-kpi-sub${sc.metaPct != null && sc.metaPct >= 50 ? ' is-warn' : ''}` },
        sc.hasProductSplit && sc.metaPct != null
          ? `${Math.round(sc.productPct)}% product · ${Math.round(sc.metaPct)}% meta`
          : `${fmt(sc.prodCardRate)} cards/${sc.unit} avg`)),
    h('div', { className: 'hermes-tp-kpi', 'data-kpi': 'tokens' },
      h('div', { className: 'hermes-tp-kpi-top' },
        h('span', { className: 'hermes-tp-kpi-lbl' }, `Token Burn · ${sc.range}`)),
      h('div', { className: 'hermes-tp-kpi-val' },
        fmt(sc.totalTokShown),
        h('span', { className: 'hermes-tp-kpi-unit' }, ' tok')),
      h('div', { className: 'hermes-tp-kpi-sub' },
        `avg ${fmt(sc.avgTokRate)}/${sc.unit} · peak ${fmt(sc.peakTokRate)}`)))
}

// Historic Efficiency Chart: rolling val/Mtok (or cards/Mtok) + optional Product Signal % overlay.
const EH = 136
export function EfficiencyChart({ eff, view, syncIdx = null, onSyncIdx = null }) {
  const [mode, setMode] = useState(null)
  const [showSignal, setShowSignal] = useState(true)
  const [hover, setHover] = useState(null)
  if (!eff || eff.len < 2) return null

  const activeMode = eff.hasValue ? (mode || 'val') : 'cards'
  const series = activeMode === 'val' ? eff.valPerMtok : eff.cardsPerMtok
  const validVals = series.filter((v) => v != null && Number.isFinite(v))
  const len = eff.len
  const t0 = eff.t0, bs = eff.bs
  const topPad = 14, botPad = 16
  const plotH = EH - topPad - botPad
  const x = (i) => (i / Math.max(len - 1, 1)) * W

  const rawMin = validVals.length ? Math.min(0, ...validVals) : 0
  const rawMax = validVals.length ? Math.max(0.1, ...validVals) : 1
  const span = Math.max(rawMax - rawMin, 0.1)
  const yMax = rawMax + span * 0.08
  const yMin = rawMin < 0 ? rawMin - span * 0.08 : 0
  const y = (v) => topPad + ((yMax - v) / Math.max(yMax - yMin, 1e-6)) * plotH
  const yZero = y(0)
  const yPct = (pct) => topPad + ((100 - Math.max(0, Math.min(100, pct))) / 100) * plotH

  // Build contiguous line segments skipping null gaps.
  const buildSegments = (arr, yFn) => {
    const segs = []
    let cur = []
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i]
      if (v != null && Number.isFinite(v)) cur.push([i, v])
      else if (cur.length) { segs.push(cur); cur = [] }
    }
    if (cur.length) segs.push(cur)
    return segs.map((pts) => ({
      pts,
      d: pts.map(([i, v], k) => `${k ? 'L' : 'M'}${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('')
    }))
  }

  const primarySegs = buildSegments(series, y)
  const signalSegs = showSignal && eff.hasProductSplit ? buildSegments(eff.productSharePct, yPct) : []
  const lastVal = [...series].reverse().find((v) => v != null && Number.isFinite(v)) ?? null
  const primaryColor = activeMode === 'val'
    ? (lastVal != null && lastVal < 0 ? VALUE_RED : VALUE_GREEN)
    : '#60a5fa'
  const rollLabel = `${Math.round((eff.winBuckets * bs) / 60)}m rolling`

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (!r.width) return
    const i = Math.round(((e.clientX - r.left) / r.width) * (len - 1))
    if (i >= 0 && i < len) {
      setHover({ i, px: e.clientX - r.left, w: r.width })
      onSyncIdx?.(i)
    } else {
      setHover(null)
      onSyncIdx?.(null)
    }
  }
  const onLeave = () => { setHover(null); onSyncIdx?.(null) }
  const activeIdx = hover ? hover.i : (syncIdx != null && syncIdx >= 0 && syncIdx < len ? syncIdx : null)
  const ticksAxis = [0, Math.floor(len / 2), len - 1]
  const gradId = `hermes-tp-eff-${activeMode}`

  return h('section', { className: 'hermes-tp-chart hermes-tp-card hermes-tp-effchart', 'data-chart': 'efficiency' },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, 'Historic Efficiency'),
      h('span', { className: 'hermes-tp-now' },
        h('span', { className: `hermes-tp-big ${activeMode === 'val' ? (lastVal == null ? '' : lastVal >= 0 ? 'is-pos' : 'is-neg') : ''}`.trim(), 'data-now': 'efficiency' },
          activeMode === 'val' ? fmtSigned(lastVal) : fmt(lastVal)),
        h('span', { className: 'hermes-tp-lbl' }, `${activeMode === 'val' ? 'val/Mtok' : 'cards/Mtok'} · ${rollLabel}`)),
      h('span', { className: 'hermes-tp-chead-right' },
        eff.hasProductSplit ? h('button', {
          type: 'button',
          className: `hermes-tp-pillbtn${showSignal ? ' is-on' : ''}`,
          'aria-pressed': showSignal,
          'data-toggle-signal': '',
          onClick: () => setShowSignal(!showSignal),
          title: 'Overlay rolling product-vs-meta card signal %'
        }, h('span', { className: 'hermes-tp-dot', style: { background: VALUE_AMBER } }), 'Prod %') : null,
        eff.hasValue ? h(Seg, {
          label: 'Efficiency metric',
          value: activeMode,
          options: ['val', 'cards'],
          onPick: setMode,
          render: (m) => m === 'val' ? 'val/Mtok' : 'cards/Mtok'
        }) : null)),
    h('div', { className: 'hermes-tp-plot', onMouseMove: onMove, onMouseLeave: onLeave },
      h('svg', { viewBox: `0 0 ${W} ${EH}`, preserveAspectRatio: 'none', height: EH, width: '100%', role: 'img', 'aria-label': 'Historic efficiency over time' },
        h('defs', null,
          h('linearGradient', { id: gradId, x1: '0', y1: '0', x2: '0', y2: '1' },
            h('stop', { offset: '0%', stopColor: primaryColor, stopOpacity: 0.24 }),
            h('stop', { offset: '100%', stopColor: primaryColor, stopOpacity: 0.01 }))),
        h('line', { x1: 0, x2: W, y1: topPad + plotH * 0.25, y2: topPad + plotH * 0.25, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: topPad + plotH * 0.5, y2: topPad + plotH * 0.5, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: topPad + plotH * 0.75, y2: topPad + plotH * 0.75, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: yZero, y2: yZero, stroke: 'var(--ui-stroke-secondary, #2a2f39)', strokeDasharray: yMin < 0 ? '3 3' : undefined }),
        primarySegs.map((seg, idx) => seg.pts.length >= 2 ? h('path', {
          key: `area-${idx}`,
          d: `${seg.d}L${x(seg.pts[seg.pts.length - 1][0]).toFixed(1)},${yZero.toFixed(1)}L${x(seg.pts[0][0]).toFixed(1)},${yZero.toFixed(1)}Z`,
          fill: `url(#${gradId})`
        }) : null),
        signalSegs.map((seg, idx) => seg.pts.length >= 2 ? h('path', {
          key: `sig-${idx}`, 'data-line': 'product-share',
          d: seg.d, fill: 'none', stroke: VALUE_AMBER, strokeWidth: 1.25, strokeDasharray: '3 3', strokeOpacity: 0.85, vectorEffect: 'non-scaling-stroke'
        }) : null),
        primarySegs.map((seg, idx) => seg.pts.length >= 2
          ? h('path', {
              key: `line-${idx}`, 'data-line': activeMode === 'val' ? 'val-per-mtok' : 'cards-per-mtok',
              d: seg.d, fill: 'none', stroke: primaryColor, strokeWidth: 1.85, vectorEffect: 'non-scaling-stroke'
            })
          : h('circle', {
              key: `pt-${idx}`, 'data-line': activeMode === 'val' ? 'val-per-mtok' : 'cards-per-mtok',
              cx: x(seg.pts[0][0]).toFixed(1), cy: y(seg.pts[0][1]).toFixed(1), r: 2.5, fill: primaryColor
            })),
        h('text', { x: 2, y: 11, className: 'hermes-tp-axis' }, `${activeMode === 'val' ? fmtSigned(rawMax) : fmt(rawMax)} ${activeMode === 'val' ? 'val/Mtok' : 'cards/Mtok'}`),
        yMin < 0 ? h('text', { x: 2, y: EH - 18, className: 'hermes-tp-axis' }, fmtSigned(rawMin)) : null,
        showSignal && eff.hasProductSplit ? h('text', { x: W - 2, y: 11, textAnchor: 'end', className: 'hermes-tp-axis hermes-tp-axis-amber' }, '100% prod') : null,
        activeIdx != null ? h('line', { x1: x(activeIdx), x2: x(activeIdx), y1: 0, y2: EH - 12, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 0.9, strokeDasharray: hover ? undefined : '2 2' }) : null),
      h('div', { className: 'hermes-tp-ticks' }, ticksAxis.map((i, idx) => h('span', { key: idx }, timeLabel(t0 + i * bs, view.range)))),
      hover ? h('div', {
        className: 'hermes-tp-tip', role: 'tooltip',
        style: { ...(hover.px > hover.w / 2 ? { right: `${hover.w - hover.px + 10}px` } : { left: `${hover.px + 10}px` }), top: '4px' }
      },
        h('div', { className: 'hermes-tp-tiptime' }, `${timeLabel(t0 + hover.i * bs, view.range)} · ${rollLabel}`),
        eff.hasValue ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', null, 'val / Mtok'),
          h('span', { className: `hermes-tp-num ${eff.valPerMtok[hover.i] > 0 ? 'is-pos' : eff.valPerMtok[hover.i] < 0 ? 'is-neg' : ''}`.trim() }, fmtSigned(eff.valPerMtok[hover.i]))) : null,
        h('div', { className: 'hermes-tp-tiprow' },
          h('span', null, 'cards / Mtok'),
          h('span', { className: 'hermes-tp-num' }, fmt(eff.cardsPerMtok[hover.i]))),
        eff.hasProductSplit ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', null, 'Product signal'),
          h('span', { className: 'hermes-tp-num' }, eff.productSharePct[hover.i] != null ? `${Math.round(eff.productSharePct[hover.i])}%` : '\u2013')) : null,
        h('div', { className: 'hermes-tp-tiprow is-missing' },
          h('span', null, 'Bucket'),
          h('span', { className: 'hermes-tp-num' }, `${fmt(eff.tokIo[hover.i])} tok · ${fmt(eff.prodOut[hover.i])} prod`))) : null))
}

// Value Throughput: mirrored captured (+) / lost (-) flow by gateway, rolling net velocity line,
// zero-axis event tick line (hover = rationale, click = human score override), plus cumulative equity curve mode.
const VALUE_GREEN = '#3ddc97'
const VALUE_RED = '#ef4444'
const VALUE_AMBER = '#f59e0b'
const VALUE_MODES = [['flow', 'Flow'], ['cum', 'Cumul']]
const VH = 132

export function CalibrationQueue({ count = 0, loadCandidates, onOverride }) {
  const [open, setOpen] = useState(false)
  const [queue, setQueue] = useState([])
  const [savedCount, setSavedCount] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [reason, setReason] = useState('')
  const pending = useRef(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const total = Math.max(count, savedCount)
  const load = async () => {
    if (pending.current) return
    pending.current = true
    setOpen(true); setBusy(true); setError(null)
    try {
      const body = await loadCandidates()
      if (!Array.isArray(body?.candidates) || !Number.isInteger(body.calibration_count)) throw Error('Invalid calibration response')
      if (alive.current) {
        setQueue(body.candidates)
        setSavedCount(body.calibration_count)
      }
    } catch (e) {
      if (alive.current) setError(String(e?.message || e).slice(0, 200))
    } finally {
      pending.current = false
      if (alive.current) setBusy(false)
    }
  }
  const rate = async (score) => {
    if (pending.current || !queue.length) return
    pending.current = true
    setBusy(true); setError(null)
    const item = queue[0]
    try {
      const ok = await onOverride({ item_id: item.item_id, score, reason: reason.trim(), title: item.title, gateway: item.gateway })
      if (!ok) throw Error('Rating was not saved. Try again.')
      if (alive.current) {
        setQueue((items) => items.slice(1))
        setSavedCount(total + 1)
        setReason('')
      }
    } catch (e) {
      if (alive.current) setError(String(e?.message || e).slice(0, 200))
    } finally {
      pending.current = false
      if (alive.current) setBusy(false)
    }
  }
  if (!loadCandidates || !onOverride || (total >= 12 && !open)) return null
  const item = queue[0]
  return h('div', { 'data-calibration': '', style: { marginTop: 6 } },
    total < 12 ? h('button', {
      type: 'button', className: 'hermes-tp-btn', 'data-calibrate-pill': '',
      'aria-expanded': open, disabled: busy,
      onClick: () => open ? setOpen(false) : void load()
    }, `Calibrate (${total}/12)`) : null,
    open ? h('div', { className: 'hermes-tp-vover', 'data-calibration-strip': '', 'aria-busy': busy },
      h('div', { className: 'hermes-tp-vover-row' },
        h('strong', { role: 'status' }, total >= 12 ? 'Calibration complete — 12 anchors saved.' : `Calibration ${total}/12`),
        h('button', { type: 'button', className: 'hermes-tp-btn is-quiet', disabled: busy, 'aria-label': 'Close calibration', onClick: () => setOpen(false) }, '\u00d7')),
      total < 12 && item ? [
        h('strong', { key: 'title', 'data-calibration-item': item.item_id }, item.title || item.item_id),
        h('div', { key: 'context', className: 'hermes-tp-vwhy' },
          `${item.kind} · score ${item.settled_value}/10` + (item.is_self_regression ? ' · self-regression' : '') + (item.tokens != null ? ` · ${fmt(item.tokens)} tokens` : '') + (item.rationale ? ` — ${item.rationale}` : '')),
        h('input', { key: 'reason', type: 'text', maxLength: 300, value: reason, disabled: busy,
          className: 'hermes-tp-vreason', placeholder: 'Optional short reason', 'aria-label': 'Calibration reason', onChange: (e) => setReason(e.target.value) }),
        h('div', { key: 'scores', className: 'hermes-tp-svquick', role: 'group', 'aria-label': 'Rate value 0 to 10' },
          Array.from({ length: 11 }, (_, score) => h('button', { key: score, type: 'button', disabled: busy,
            'aria-label': `Rate ${score}`, onClick: () => void rate(score) }, String(score))))
      ] : total < 12 ? h('div', { role: 'status' }, busy ? 'Loading candidates…' : 'No more unrated candidates available.') : null,
      error ? h('div', { role: 'alert', className: 'hermes-tp-warn' }, error) : null,
      total < 12 && !item && !busy ? h('button', { type: 'button', className: 'hermes-tp-btn', onClick: () => void load() }, 'Reload candidates') : null) : null)
}

export function ValueChart({ value, view, gws, colors, onOverride = null, onCalibrationCandidates = null, overrideBusy = false, overrideError = null, syncIdx = null, onSyncIdx = null }) {
  const [mode, setMode] = useState('flow')
  const [hover, setHover] = useState(null)
  const [selected, setSelected] = useState(null)
  const [scoreDraft, setScoreDraft] = useState('')
  const [reasonDraft, setReasonDraft] = useState('')
  if (!validValue(value)) return null

  const t0 = value.since, bs = value.bucket_s
  const len = Math.max(value.net?.length ?? 0, 2)
  const gwSet = new Set(gws)
  const visibleTicks = (value.ticks || []).filter((tk) => !gwSet.size || gwSet.has(tk.gw))

  // Per-bucket positive / negative rates across visible gateways (in chosen view.unit).
  const posLayers = []
  const negLayers = []
  const posTotal = new Array(len).fill(0)
  const negTotal = new Array(len).fill(0)
  for (const g of gws) {
    const p = value.pos?.[g]
    if (Array.isArray(p) && p.some((v) => v > 0)) {
      const rates = toRate(p, bs, view.unit)
      posLayers.push({ g, v: rates })
      rates.forEach((v, i) => { posTotal[i] += v || 0 })
    }
    const ng = value.neg?.[g]
    if (Array.isArray(ng) && ng.some((v) => v > 0)) {
      const rates = toRate(ng, bs, view.unit)
      negLayers.push({ g, v: rates })
      rates.forEach((v, i) => { negTotal[i] += v || 0 })
    }
  }

  // Rolling net velocity line scaled to view.unit (all gateways from server when unfiltered, or visible recomputed when filtered).
  const unfiltered = gws.length >= (value.gateways?.length || 0)
  const rollRate = unfiltered
    ? (value.net_rate_per_min || []).map((r) => valueRateInUnit(r, view.unit) || 0)
    : (() => {
        const w = Math.max(1, Math.round(((value.rolling_min || 15) * 60) / bs))
        const bucketNet = Array.from({ length: len }, (_, i) => {
          let s = 0
          for (const g of gws) s += (value.pos?.[g]?.[i] || 0) - (value.neg?.[g]?.[i] || 0)
          return s
        })
        const out = []
        let acc = 0
        for (let i = 0; i < len; i++) {
          acc += bucketNet[i]
          if (i >= w) acc -= bucketNet[i - w]
          const denomMin = (Math.min(i + 1, w) * bs) / 60
          out.push(valueRateInUnit(acc / Math.max(denomMin, 1), view.unit) || 0)
        }
        return out
      })()

  // Cumulative equity curve across [since, now) for visible gateways.
  const cumCurve = unfiltered && Array.isArray(value.cum)
    ? value.cum
    : (() => {
        const out = []
        let acc = 0
        for (let i = 0; i < len; i++) {
          for (const g of gws) acc += (value.pos?.[g]?.[i] || 0) - (value.neg?.[g]?.[i] || 0)
          out.push(acc)
        }
        return out
      })()

  const mid = VH * 0.52
  const topPad = 14, botPad = 16
  const x = (i) => (i / Math.max(len - 1, 1)) * W
  const tx = (t) => Math.max(2, Math.min(W - 2, ((t - t0) / Math.max(value.now - t0, 1)) * W))

  const flowMax = Math.max(...posTotal, ...negTotal, ...rollRate.map((r) => Math.abs(r)), 1e-6)
  const cumMax = Math.max(...cumCurve.map((c) => Math.abs(c)), 1e-6)
  const yuFlow = (v) => mid - (v / flowMax) * (mid - topPad)
  const ydFlow = (v) => mid + (v / flowMax) * (VH - mid - botPad)
  const yNetFlow = (v) => v >= 0 ? yuFlow(v) : ydFlow(-v)
  const yCum = (v) => v >= 0 ? mid - (v / cumMax) * (mid - topPad) : mid + (-v / cumMax) * (VH - mid - botPad)

  const paths = []
  if (mode === 'flow') {
    const stack = (L, yFn, opacity, side, fixedColor = null) => {
      let base = new Array(len).fill(0)
      for (const l of L) {
        const top = base.map((b, i) => b + (l.v[i] || 0))
        const d = 'M' + top.map((v, i) => `${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('L') + 'L' +
          base.map((_, j) => `${x(len - 1 - j).toFixed(1)},${yFn(base[len - 1 - j]).toFixed(1)}`).join('L') + 'Z'
        paths.push(h('path', { key: side + l.g, d, fill: fixedColor || colors[l.g] || VALUE_GREEN, fillOpacity: opacity, 'data-gw': l.g, 'data-side': side }))
        base = top
      }
    }
    stack(posLayers, yuFlow, 0.45, 'up')
    stack(negLayers, ydFlow, 0.55, 'down', VALUE_RED)
    if (rollRate.length >= 2) {
      const d = rollRate.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${yNetFlow(v).toFixed(1)}`).join('')
      paths.push(h('path', { key: 'net-rate', 'data-line': 'net-rate', d, fill: 'none', stroke: 'var(--ui-text-primary, #e5e7eb)', strokeWidth: 1.6, vectorEffect: 'non-scaling-stroke' }))
    }
  } else if (cumCurve.length >= 2) {
    const dLine = cumCurve.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${yCum(v).toFixed(1)}`).join('')
    const lastCum = cumCurve[cumCurve.length - 1] ?? 0
    const stroke = lastCum >= 0 ? VALUE_GREEN : VALUE_RED
    const dArea = `${dLine}L${x(len - 1).toFixed(1)},${mid.toFixed(1)}L${x(0).toFixed(1)},${mid.toFixed(1)}Z`
    paths.push(h('path', { key: 'cum-area', d: dArea, fill: stroke, fillOpacity: 0.16 }))
    paths.push(h('path', { key: 'cum-line', 'data-line': 'cum', d: dLine, fill: 'none', stroke, strokeWidth: 1.7, vectorEffect: 'non-scaling-stroke' }))
  }

  // Group ticks by bucket index for hover tooltip lookup.
  const bucketTicks = (i) => {
    const lo = t0 + i * bs, hi = lo + bs
    return visibleTicks.filter((tk) => tk.t >= lo && tk.t < hi)
  }

  const pickTick = (tk) => {
    if (!onOverride || !tk) return
    setSelected(tk)
    setScoreDraft(String(tk.raw_score != null ? tk.raw_score : Math.min(10, Math.max(0, Math.abs(tk.delta)))))
    setReasonDraft('')
  }

  const submitOverride = async (e) => {
    e.preventDefault()
    if (!selected || !onOverride || scoreDraft === '') return
    const num = Number(scoreDraft)
    if (!Number.isFinite(num) || num < 0 || num > 10) return
    const ok = await onOverride({
      item_id: selected.item_id,
      score: num,
      reason: reasonDraft.trim(),
      title: selected.title,
      gateway: selected.gw
    })
    if (ok) setSelected(null)
  }

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (!r.width) return
    const i = Math.round(((e.clientX - r.left) / r.width) * (len - 1))
    const vh = typeof window === 'undefined' ? 0 : window.innerHeight || 0
    const up = vh > 0 && r.top + r.height / 2 > vh / 2
    if (i >= 0 && i < len) {
      setHover({ i, px: e.clientX - r.left, w: r.width, up })
      onSyncIdx?.(i)
    } else {
      setHover(null)
      onSyncIdx?.(null)
    }
  }
  const onLeave = () => { setHover(null); onSyncIdx?.(null) }
  const activeIdx = hover ? hover.i : (syncIdx != null && syncIdx >= 0 && syncIdx < len ? syncIdx : null)

  const onPlotClick = () => {
    if (!hover || !onOverride) return
    const tks = bucketTicks(hover.i)
    if (tks.length) pickTick(tks[tks.length - 1])
  }

  const s = value.summary || {}
  const nowRate = unfiltered
    ? valueRateInUnit(s.rate_per_min, view.unit)
    : (rollRate.length ? rollRate[rollRate.length - 1] : 0)
  const grossVis = unfiltered ? s.gross : visibleTicks.filter((t) => t.delta >= 0).reduce((a, b) => a + b.delta, 0)
  const lostVis = unfiltered ? s.lost : visibleTicks.filter((t) => t.delta < 0).reduce((a, b) => a + Math.abs(b.delta), 0)
  const ticksAxis = [0, Math.floor(len / 2), len - 1]
  const hoverTks = hover ? bucketTicks(hover.i) : []

  return h('section', { className: 'hermes-tp-chart hermes-tp-card hermes-tp-vchart', 'data-chart': 'value' },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, 'Value'),
      h('span', { className: 'hermes-tp-now' },
        h('span', { className: `hermes-tp-big ${nowRate == null ? '' : nowRate >= 0 ? 'is-pos' : 'is-neg'}`, 'data-now': 'value' }, fmtSigned(nowRate)),
        h('span', { className: 'hermes-tp-lbl' }, `val/${view.unit}`)),
      h('span', { className: 'hermes-tp-vsplit', 'data-value-split': '' },
        h('span', { className: 'is-pos' }, `+${fmt(grossVis)}`),
        ' / ',
        h('span', { className: 'is-neg' }, `-${fmt(lostVis)}`)),
      unfiltered && s.val_per_mtok != null
        ? h('span', {
            className: `hermes-tp-veff ${s.val_per_mtok > 0 ? 'is-pos' : s.val_per_mtok < 0 ? 'is-neg' : ''}`.trim(),
            'data-value-eff': '',
            title: 'Net product value delivered per 1M input+output tokens (Hermes/meta overhead excluded)'
          }, `${fmtSigned(s.val_per_mtok)} val/Mtok`)
        : null,
      unfiltered && typeof s.overhead_ratio_pct === 'number'
        ? h('span', {
            className: `hermes-tp-ovbadge${s.overhead_ratio_pct >= 75 ? ' is-warn' : ''}`,
            'data-value-overhead': '',
            title: `Hermes/meta overhead share (${s.overhead_cards ?? s.overhead_items ?? 0} meta vs ${s.product_cards ?? s.scored_items ?? 0} product)`
          }, `meta ${Math.round(s.overhead_ratio_pct)}%`)
        : null,
      h('span', { className: 'hermes-tp-vmode' },
        h(Seg, { label: 'Value view', value: mode, options: VALUE_MODES.map(([k]) => k), onPick: setMode, render: (k) => VALUE_MODES.find(([id]) => id === k)?.[1] || k }))),
    h(CalibrationQueue, { count: s.calibration_count ?? 0, loadCandidates: onCalibrationCandidates, onOverride }),
    h('div', { className: 'hermes-tp-plot', onMouseMove: onMove, onMouseLeave: onLeave, onClick: onPlotClick },
      h('svg', { viewBox: `0 0 ${W} ${VH}`, preserveAspectRatio: 'none', height: VH, width: '100%', role: 'img', 'aria-label': 'Value throughput' },
        h('line', { x1: 0, x2: W, y1: topPad + (mid - topPad) * 0.5, y2: topPad + (mid - topPad) * 0.5, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: mid, y2: mid, stroke: 'var(--ui-stroke-secondary, #2a2f39)' }),
        paths,
        // Zero-axis event tick line: green up for captured value, red down for failures/rework/bug clawbacks.
        h('g', { 'data-tick-line': '' },
          visibleTicks.map((tk) => {
            const xPos = tx(tk.t)
            const mag = Math.min(10, Math.max(1, Math.abs(tk.delta)))
            const stem = 4 + (mag / 10) * 20
            const pos = tk.delta >= 0
            const y2 = pos ? mid - stem : mid + stem
            const stroke = pos ? VALUE_GREEN : (tk.kind === 'rework' ? VALUE_AMBER : VALUE_RED)
            return h('g', {
              key: tk.id, 'data-tick': tk.id, 'data-tick-kind': tk.kind,
              style: { cursor: onOverride ? 'pointer' : 'default' },
              onClick: (e) => { e.stopPropagation(); pickTick(tk) }
            },
              h('line', { x1: xPos, x2: xPos, y1: mid, y2, stroke, strokeWidth: 1.8, vectorEffect: 'non-scaling-stroke' }),
              h('title', null, `${fmtSigned(tk.delta)} · ${tk.title}${tk.rationale ? ' — ' + tk.rationale : ''}`))
          })),
        h('text', { x: 2, y: 11, className: 'hermes-tp-axis' }, mode === 'flow' ? `captured \u2191 peak ${fmt(Math.max(...posTotal, 0))}` : `net cumul peak ${fmtSigned(Math.max(...cumCurve, 0))}`),
        h('text', { x: 2, y: VH - 16, className: 'hermes-tp-axis' }, mode === 'flow' ? `lost/bugs \u2193 peak ${fmt(Math.max(...negTotal, 0))}` : `min ${fmtSigned(Math.min(...cumCurve, 0))}`),
        activeIdx != null ? h('line', { x1: x(activeIdx), x2: x(activeIdx), y1: 0, y2: VH - 12, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 0.9, strokeDasharray: hover ? undefined : '2 2' }) : null),
      h('div', { className: 'hermes-tp-ticks' }, ticksAxis.map((i, idx) => h('span', { key: idx }, timeLabel(t0 + i * bs, view.range)))),
      hover ? h('div', {
        className: 'hermes-tp-tip hermes-tp-vtip', role: 'tooltip',
        style: {
          ...(hover.px > hover.w / 2 ? { right: `${hover.w - hover.px + 10}px` } : { left: `${hover.px + 10}px` }),
          ...(hover.up ? { bottom: '16px' } : { top: '4px' })
        }
      },
        h('div', { className: 'hermes-tp-tiptime' }, `${timeLabel(t0 + hover.i * bs, view.range)} \u00b7 ${mode === 'flow' ? `net ${fmtSigned(rollRate[hover.i])}/${view.unit}` : `cumul ${fmtSigned(cumCurve[hover.i])}`}`),
        mode === 'flow' ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'is-pos' }, `+${fmt(posTotal[hover.i])}/${view.unit}`),
          h('span', { className: 'hermes-tp-num is-neg' }, `-${fmt(negTotal[hover.i])}/${view.unit}`)) : null,
        hoverTks.length ? h('div', { className: 'hermes-tp-vticks' },
          hoverTks.slice(0, 5).map((tk) => h('div', { key: tk.id, className: 'hermes-tp-vtickrow' },
            h('span', { className: tk.delta >= 0 ? 'is-pos' : 'is-neg' }, fmtSigned(tk.delta)),
            h('span', { className: 'hermes-tp-vtitle' }, tk.title || tk.item_id),
            tk.rationale ? h('div', { className: 'hermes-tp-vwhy' }, tk.rationale) : null)),
          hoverTks.length > 5 ? h('div', { className: 'hermes-tp-vwhy' }, `+${hoverTks.length - 5} more events`) : null,
          onOverride ? h('div', { className: 'hermes-tp-vwhy' }, 'Click tick to override score') : null)
          : h('div', { className: 'hermes-tp-vwhy' }, 'No value events in this bucket')) : null),
    selected ? h('form', { className: 'hermes-tp-vover', 'data-value-override': '', onSubmit: submitOverride },
      h('div', { className: 'hermes-tp-vover-head' },
        h('strong', null, selected.title || selected.item_id),
        h('span', { className: 'hermes-tp-lbl' }, ` (${selected.item_id} · was ${fmtSigned(selected.delta)})`)),
      h('div', { className: 'hermes-tp-vover-row' },
        h('input', {
          type: 'number', min: 0, max: 10, step: 0.5, value: scoreDraft, disabled: overrideBusy,
          'aria-label': 'Override score (0 to 10)', className: 'hermes-tp-vscore',
          onChange: (e) => setScoreDraft(e.target.value)
        }),
        h('input', {
          type: 'text', value: reasonDraft, disabled: overrideBusy, placeholder: 'Why? (saved for future scoring)',
          'aria-label': 'Override reason', className: 'hermes-tp-vreason',
          onChange: (e) => setReasonDraft(e.target.value)
        }),
        h('button', { type: 'submit', className: 'hermes-tp-btn', disabled: overrideBusy || scoreDraft === '' }, overrideBusy ? 'Saving…' : 'Save'),
        h('button', { type: 'button', className: 'hermes-tp-btn is-quiet', 'aria-label': 'Cancel override', onClick: () => setSelected(null) }, '\u00d7')),
      overrideError ? h('div', { className: 'hermes-tp-note hermes-tp-warn', role: 'alert' }, overrideError) : null) : null,
    h('div', { className: 'hermes-tp-vfoot' },
      `rolling ${value.rolling_min || 15}m · ${s.scored_items ?? 0} scored` +
      (s.avg_score != null ? ` (avg ${s.avg_score}/10)` : '') +
      (typeof s.product_cards === 'number' && typeof s.overhead_cards === 'number' && (s.product_cards + s.overhead_cards) > 0
        ? ` · ${s.product_cards} product · ${s.overhead_cards} meta` + (typeof s.overhead_ratio_pct === 'number' ? ` (${Math.round(s.overhead_ratio_pct)}%)` : '')
        : (s.overhead_items > 0 ? ` · ${s.overhead_items} overhead` : '')) +
      (s.pending_scores > 0 ? ` · ${s.pending_scores} pending` : '') +
      (s.inflight_items > 0 ? ` · ${s.inflight_items} in-flight (~${fmt(s.inflight_value)} val)` : '')))
}

// One budget pool's (or the total's) capacity and spend: measured spend left of "now", the capacity steps and the
// planned spend right of it, event ticks along the bottom, the burst as a shaded span.
const BH = 96
export function BudgetChart({ id, title, series: s }) {
  const top = 12, bottom = BH - 16
  const x = (t) => ((Math.min(Math.max(t, s.x0), s.x1) - s.x0) / Math.max(s.x1 - s.x0, 1)) * W
  const y = (v) => bottom - (v / s.ymax) * (bottom - top)
  const line = (pts) => pts.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join('')
  const step = (pts) => pts.map((p, i) => (i ? `H${x(p[0]).toFixed(1)}V${y(p[1]).toFixed(1)}` : `M${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`)).join('')
  const capEnd = s.cap.length ? s.cap[s.cap.length - 1][1] : null
  return h('section', { className: 'hermes-tp-bchart', 'data-budget-chart': id },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, title),
      h('span', { className: 'hermes-tp-lbl' }, `used in 7 d: ${fmt(s.base)} \u00b7 still available until ${timeLabel(s.x1, '7d')}: ${fmt(capEnd == null ? null : Math.max(0, capEnd - s.base))}`)),
    h('div', { className: 'hermes-tp-plot' },
      h('svg', { viewBox: `0 0 ${W} ${BH}`, preserveAspectRatio: 'none', height: BH, width: '100%', role: 'img', 'aria-label': `${title}: capacity and spend` },
        h('line', { x1: 0, x2: W, y1: bottom, y2: bottom, stroke: 'var(--ui-stroke-secondary, #2a2f39)' }),
        s.burst ? h('rect', { 'data-mark': 'burst', x: x(s.burst[0]), width: Math.max(1, x(s.burst[1]) - x(s.burst[0])), y: top, height: bottom - top, fill: BUDGET_COLORS.burst_start, fillOpacity: 0.12 }) : null,
        s.hist.length ? h('path', { 'data-line': 'spent', d: line(s.hist), fill: 'none', stroke: BUDGET_COLORS.spent, strokeWidth: 1.5, vectorEffect: 'non-scaling-stroke' }) : null,
        s.plan.length ? h('path', { 'data-line': 'plan', d: line(s.plan), fill: 'none', stroke: BUDGET_COLORS.spent, strokeWidth: 1.3, strokeDasharray: '4 3', vectorEffect: 'non-scaling-stroke' }) : null,
        s.cap.length ? h('path', { 'data-line': 'capacity', d: step(s.cap), fill: 'none', stroke: BUDGET_COLORS.capacity, strokeWidth: 1.3, vectorEffect: 'non-scaling-stroke' }) : null,
        s.marks.map((m, i) => h('line', {
          key: `${m.type}-${i}`, 'data-mark': m.type, x1: x(m.t), x2: x(m.t), y1: m.type.startsWith('burst') ? top : bottom - 7, y2: bottom,
          stroke: BUDGET_COLORS[m.type], strokeWidth: 1.4, strokeDasharray: m.preview ? '2 2' : undefined, vectorEffect: 'non-scaling-stroke'
        }, h('title', null, `${m.label} \u00b7 ${timeLabel(m.t, '7d')}`))),
        h('line', { 'data-now-line': '', x1: x(s.now), x2: x(s.now), y1: 2, y2: bottom, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 1, vectorEffect: 'non-scaling-stroke' }),
        h('text', { x: Math.min(x(s.now) + 3, W - 24), y: 10, className: 'hermes-tp-axis' }, 'now')),
      h('div', { className: 'hermes-tp-ticks' },
        h('span', null, timeLabel(s.x0, '7d')), h('span', null, timeLabel(s.x1, '7d')))))
}

// Raise (a burst on the budget): one button with the picked factor and duration; "…" shows the pickers. The cost per
// pool is the button's hover text; a reserve or 5-hour warning shows as one line. Running: time left and End.
export function BurstControl({ throttle, budget, pick, setPick, onStart, onEnd, error, now }) {
  const [choosing, setChoosing] = useState(false)
  if (pacingIsOff(throttle) || throttle?.mode !== 'auto') return null // no budget to raise
  const burst = throttle?.burst?.active ? throttle.burst : null
  const running = burstText(burst, now)
  if (running) {
    return h('div', { className: 'hermes-tp-burst', 'data-slot': 'burst' },
      h('span', { className: 'hermes-tp-ttext', 'data-burst': String(burst.factor) }, running),
      h('button', { type: 'button', className: 'hermes-tp-btn', onClick: onEnd }, 'End raise'),
      error ? h('div', { className: 'hermes-tp-note', role: 'alert' }, `Raise not changed: ${error}`) : null)
  }
  const proj = budget?.projection
  const fresh = proj && proj.factor === pick.factor && proj.hours === pick.hours
  const rows = fresh ? Object.entries(proj.pools || {}).map(([p, pr]) => projectionText(p, pr, proj.factor)) : []
  const warns = rows.flatMap((r) => [r.warn, r.warn5h].filter(Boolean))
  const tip = fresh ? rows.map((r) => r.text).join('\n') : 'Costing this raise…'
  return h('div', { className: 'hermes-tp-burst', 'data-slot': 'burst' },
    h('div', { className: 'hermes-tp-brow' },
    choosing ? [
      h(Seg, { key: 'f', label: 'Raise factor', value: pick.factor, options: BURST_FACTORS, onPick: (f) => setPick({ ...pick, factor: f }), render: fmtFactor }),
      h(Seg, { key: 'h', label: 'Raise duration', value: pick.hours, options: BURST_HOURS, onPick: (hrs) => setPick({ ...pick, hours: hrs }), render: fmtHours })
    ] : null,
    h('button', { type: 'button', className: 'hermes-tp-btn', disabled: !fresh, title: tip, 'data-raise-tip': tip, onClick: () => onStart(pick) },
      `Raise ${fmtFactor(pick.factor)} · ${fmtHours(pick.hours)}`),
    h('button', { type: 'button', className: 'hermes-tp-btn is-quiet', 'aria-expanded': choosing, 'aria-label': 'Choose how much and how long', onClick: () => setChoosing(!choosing) }, '…')),
    warns.length ? h('div', { className: 'hermes-tp-warn hermes-tp-wline', role: 'alert', 'data-raise-warn': '' }, `⚠ ${warns[0]}${warns.length > 1 ? ` (+${warns.length - 1} more on hover)` : ''}`) : null,
    error ? h('div', { className: 'hermes-tp-note', role: 'alert' }, `Raise not changed: ${error}`) : null)
}

// The 7-day forecast, folded away: per pool and in total, what was used, what the planner means to use and what is
// available, with refills and raises marked.
export function ForecastSection({ budget, throttle, pick, now = Date.now() / 1000, defaultOpen = false }) {
  const pools = Object.keys(budget?.pools || {})
  if (!pools.length) return null
  const burst = throttle?.burst?.active ? throttle.burst : budget?.burst?.active ? budget.burst : null
  const preview = !burst && throttle?.mode === 'auto' ? pick : null
  const opts = { burst, preview, now }
  return h('details', { className: 'hermes-tp-budget', 'data-slot': 'forecast', open: defaultOpen || undefined },
    h('summary', null, h('h3', null, 'Forecast · 7 days')),
    h('div', { className: 'hermes-tp-chead' },
      h('span', { className: 'hermes-tp-blegend' },
        [['spent', 'used', BUDGET_COLORS.spent, false], ['plan', 'planned', BUDGET_COLORS.spent, true], ['capacity', 'available', BUDGET_COLORS.capacity, false],
          ['reset', 'refill', BUDGET_COLORS.reset], ['reset_early', 'early refill', BUDGET_COLORS.reset_early], ['account_added', 'account added', BUDGET_COLORS.account_added], ['burst', 'raise', BUDGET_COLORS.burst_start]]
          .map(([k, label, color, dashed]) => h('span', { key: k, className: 'hermes-tp-bkey' },
            h('span', { className: dashed == null ? 'hermes-tp-tick' : dashed ? 'hermes-tp-dash' : 'hermes-tp-solid', style: { borderColor: color } }), label)))),
    h(BudgetChart, { key: 'total', id: 'total', title: 'All subscriptions', series: chartSeries(budget, null, opts) }),
    pools.map((p) => h(BudgetChart, { key: p, id: p, title: poolName(p), series: chartSeries(budget, p, opts) })))
}

// Shown when the panel offers Budget (a budget publisher exists or existed lately; hidden on an older backend).
export const showPacing = (throttle) => {
  const state = pacingState(throttle)
  return !!state && !(state === 'unavailable' && throttle?.pacing?.budget_seen === false)
}

const CHOICES = [['budget', 'Budget'], ['limit', 'Limit'], ['no_limit', 'No limit']]
const CHOICE_TIP = { budget: 'The subscription budget decides', limit: 'Your number in thousands of tokens per minute; with the budget on, the lower of the two applies', no_limit: 'Nothing limits spend, the budget included' }

// Budget / Limit / No limit and the limit field. A number is sent with Enter or Set only; leaving the field or picking
// another choice drops it. `onLimit(choice, capPerMin)`.
export function LimitControl({ throttle, onLimit, busy = false }) {
  const current = limitChoice(throttle)
  const [pick, setPick] = useState(null)
  const [draft, setDraft] = useState(null)
  const [bad, setBad] = useState(false)
  const shown = pick ?? current
  const own = typeof throttle?.user_cap_per_s === 'number' ? throttle.user_cap_per_s : (throttle?.percent ?? 0) >= 100 ? 0 : null
  const k = own == null ? null : (own * 60) / 1000
  const value = draft ?? (current === 'limit' && k != null ? String(k >= 10 ? Math.round(k) : Math.round(k * 10) / 10) : '')
  const choices = CHOICES.filter(([c]) => c !== 'budget' || budgetOffered(throttle))
  const choose = (c) => {
    setBad(false); setDraft(null)
    if (c === 'limit') { setPick(current === 'limit' ? null : 'limit'); return }
    setPick(null)
    if (c !== current) onLimit?.(c, null)
  }
  const commit = () => {
    if (draft == null) return
    const v = parseLimitK(draft)
    if (v === undefined) { setBad(true); return }
    setBad(false); setDraft(null); setPick(null)
    if (!(current === 'limit' && own != null && Math.abs(own * 60 - v) < 1)) onLimit?.('limit', v)
  }
  return h('div', { className: 'hermes-tp-limitctl', 'data-slot': 'limit-control' },
    h('div', { className: 'hermes-tp-seg', role: 'group', 'aria-label': 'What limits token spend' },
      choices.map(([c, label]) => h('button', {
        key: c, type: 'button', 'data-choice': c, className: c === shown ? 'is-on' : '', 'aria-pressed': c === shown,
        title: CHOICE_TIP[c], disabled: !onLimit || busy, onClick: () => choose(c)
      }, label))),
    shown === 'limit' ? h('label', { className: 'hermes-tp-limit' },
      h('input', {
        type: 'text', inputMode: 'decimal', size: 6, value, placeholder: current === 'limit' && own == null ? 'above budget' : 'e.g. 150',
        disabled: !onLimit || busy, 'aria-label': 'Limit, thousands of tokens per minute', 'aria-invalid': bad ? 'true' : undefined,
        onChange: (e) => setDraft(e.target.value),
        onKeyDown: (e) => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') { setDraft(null); setPick(null); setBad(false) } }
      }), h('span', { className: 'hermes-tp-lbl' }, 'k/min'),
      draft != null ? h('button', { type: 'button', className: 'hermes-tp-btn', onClick: commit }, 'Set') : null) : null,
    bad ? h('span', { className: 'hermes-tp-warn', role: 'alert' }, 'e.g. 150 or 1.5m') : null)
}

// Design C: three tiles (spending now, the limit, card slots), the controls (choice, field, raise) and one row per
// subscription with a block per account.
export function TokenTiles({ throttle, unit, onLimit, busy = false, error, budget, pick, setPick, onBurst, onEndBurst, burstError, now = Date.now() / 1000 }) {
  if (!throttle) return null
  const t = tiles(throttle, unit)
  const tile = (key, label, big, of, note, extra = {}) => h('div', { key, className: 'hermes-tp-tile', 'data-tile': key, ...extra },
    h('div', { className: 'hermes-tp-tlabel' }, label),
    h('div', { className: 'hermes-tp-tbig' }, big, of ? h('span', { className: 'hermes-tp-tof' }, ` / ${of}`) : null),
    h('div', { className: 'hermes-tp-tnote' }, note))
  const scope = scopeText(throttle)
  const showSlots = Boolean(t.slots && (t.slots.big !== '0' || t.slots.of != null || !/no slot limit/i.test(t.slots.note || '')))
  return h('section', { className: 'hermes-tp-tiles-wrap', 'data-slot': 'spend', 'data-state': t.state },
    h('div', { className: `hermes-tp-tiles${showSlots ? '' : ' is-two'}` },
      tile('rate', 'Spending now', fmt(t.rate), null, `tokens / ${unit === 'm' ? 'min' : unit === 's' ? 'sec' : 'hour'}`),
      tile('limit', t.limitLabel, t.limitBig, null, t.limitNote, { title: scope ? `${scope}\n${scopeTitle(throttle)}` : undefined }),
      showSlots ? tile('slots', 'Card slots', t.slots.big, t.slots.of, t.slots.note) : null),
    h('div', { className: 'hermes-tp-ctlrow' },
      h(LimitControl, { key: t.choice, throttle, onLimit, busy }),
      onBurst ? h(BurstControl, { throttle, budget, pick, setPick, onStart: onBurst, onEnd: onEndBurst, error: burstError, now }) : null),
    error ? h('div', { className: 'hermes-tp-note', role: 'alert' }, error.startsWith('partly saved') ? `Limit ${error}` : `Limit not saved: ${error}`) : null,
    (throttle.pools || []).length ? h('div', { className: 'hermes-tp-accts', role: 'list', 'aria-label': 'Subscriptions' },
      throttle.pools.map((pool) => {
        const r = accountRow(pool, throttle, now)
        const blocks = r.total == null ? [] : Array.from({ length: Math.min(r.total, 24) }, (_, k) => k < r.usable)
        return h('div', { key: r.provider, role: 'listitem', className: `hermes-tp-acct is-${r.state}`, 'data-pool': r.provider, 'data-pool-state': r.state, title: r.title },
          h('span', { className: 'hermes-tp-aname' }, r.name),
          h('span', { className: 'hermes-tp-blocks', 'aria-hidden': true },
            blocks.map((on, k) => h('span', { key: k, className: on ? 'is-on' : '' }))),
          h('span', { className: 'hermes-tp-aleft' }, r.text))
      })) : null)
}

const CONCURRENCY_STATE_META = {
  expand: { label: 'Expand', tone: 'pos' },
  steady: { label: 'Steady', tone: 'neutral' },
  cap_high_overhead: { label: 'Capped (high meta)', tone: 'warn' },
  contract_low_headroom: { label: 'Contract (tight pool)', tone: 'warn' },
  contract_negative_value: { label: 'Contract (val/Mtok ≤ 0)', tone: 'neg' },
  contract_critical_headroom: { label: 'Contract (critical pool)', tone: 'neg' },
  hold_zero_cap: { label: 'Hold (cap 0)', tone: 'neg' }
}

// Fleet concurrency guidance card: shows recommended max_in_progress steered by live pool-llm headroom,
// net product val/Mtok, and meta overhead ratio (with anti-oscillation hysteresis).
export function ConcurrencyGuidance({ guidance }) {
  if (!guidance || typeof guidance.recommended_max_in_progress !== 'number') return null
  const meta = CONCURRENCY_STATE_META[guidance.state] || { label: String(guidance.state || 'Steady'), tone: 'neutral' }
  const hr = guidance.pool_llm_headroom || {}
  const hrPct = typeof hr.headroom_pct === 'number' && Number.isFinite(hr.headroom_pct) ? hr.headroom_pct : null
  const vpm = typeof guidance.val_per_mtok === 'number' && Number.isFinite(guidance.val_per_mtok) ? guidance.val_per_mtok : null
  const ovPct = typeof guidance.overhead_ratio_pct === 'number' && Number.isFinite(guidance.overhead_ratio_pct) ? guidance.overhead_ratio_pct : null
  const routes = typeof hr.total_routes === 'number' && hr.total_routes > 0
    ? ` (${hr.healthy_routes ?? 0}/${hr.total_routes} healthy)`
    : ''
  return h('section', {
    className: `hermes-tp-cg is-${meta.tone}`,
    'data-slot': 'concurrency-guidance',
    'data-concurrency-state': guidance.state || 'steady'
  },
    h('div', { className: 'hermes-tp-cg-head' },
      h('span', { className: 'hermes-tp-cg-title' }, 'Fleet Concurrency'),
      h('span', { className: 'hermes-tp-cg-target', 'data-concurrency-target': String(guidance.recommended_max_in_progress) },
        `max_in_progress ${guidance.recommended_max_in_progress}`),
      h('span', { className: 'hermes-tp-lbl' }, `(${guidance.min_slots ?? 2}–${guidance.max_slots ?? 16})`),
      h('span', { className: 'hermes-tp-cg-pills' },
        guidance.hysteresis_applied
          ? h('span', { className: 'hermes-tp-cg-pill is-neutral', 'data-concurrency-hysteresis': '' }, 'damped')
          : null,
        h('span', { className: `hermes-tp-cg-pill is-${meta.tone}`, 'data-concurrency-badge': '' }, meta.label))),
    h('div', { className: 'hermes-tp-cg-signals' },
      h('span', { 'data-concurrency-headroom': '' },
        `pool-llm headroom: ${hrPct == null ? 'n/a' : `${Math.round(hrPct)}%`}${routes}`),
      h('span', {
        className: vpm == null ? '' : vpm > 0 ? 'is-pos' : 'is-neg',
        'data-concurrency-val-mtok': ''
      }, `val/Mtok: ${vpm == null ? 'n/a' : fmtSigned(vpm)}`),
      ovPct != null
        ? h('span', {
            className: ovPct >= 75 ? 'is-warn' : '',
            'data-concurrency-overhead': ''
          }, `meta: ${Math.round(ovPct)}%`)
        : null),
    guidance.reason
      ? h('div', { className: 'hermes-tp-cg-reason', 'data-concurrency-reason': '' }, guidance.reason)
      : null)
}

// Breakdowns tab: Gateway efficiency leaderboard, Model spend share, and recent scored Value events.
export function BreakdownsView({ payload, valuePayload, sinkPayload = null, sinkStatus = null, modelPayload, modelStatus, view, filter, setFilter, colors, modelColors, onOverride = null, overrideBusy = false, overrideError = null }) {
  const [selectedTick, setSelectedTick] = useState(null)
  const [scoreDraft, setScoreDraft] = useState('')
  const [reasonDraft, setReasonDraft] = useState('')
  useEffect(() => { setSelectedTick(null) }, [view.range])
  const editorRef = useRef(null)
  useEffect(() => {
    if (!selectedTick) return
    editorRef.current?.scrollIntoView?.({ block: 'nearest' })
    editorRef.current?.querySelector('input')?.focus()
  }, [selectedTick])
  const gwRows = useMemo(() => computeGatewayBreakdown(payload, valuePayload, view), [payload, valuePayload, view.cache])
  const modelRows = useMemo(() => computeModelBreakdown(modelPayload, view), [modelPayload, view.cache, view.unit])
  const hasValue = validValue(valuePayload)
  const hasProductSplit = Boolean(payload?.product_cards_out)
  const laneRows = efficiencyMetrics(payload, valuePayload).byLane
  // Never relabel a selected 1h/6h/7d ledger as 24h. The separate query shares
  // the normal value cache key, so a selected 24h view needs no extra request.
  const sinks = sinkPayload?.range === '24h' && Array.isArray(sinkPayload.top_token_sinks) ? sinkPayload.top_token_sinks : []
  const ticks = useMemo(() => {
    if (!hasValue || !Array.isArray(valuePayload.ticks)) return []
    const visible = visibleGateways(payload?.gateways || [], filter)
    const gwSet = new Set(visible)
    return [...valuePayload.ticks]
      .filter((tk) => !gwSet.size || gwSet.has(tk.gw))
      .sort((a, b) => (b.t - a.t) || (Math.abs(b.delta) - Math.abs(a.delta)))
      .slice(0, 12)
  }, [valuePayload, payload?.gateways, filter.solo, filter.hidden])

  const openTick = (tk) => {
    if (!onOverride) return
    setSelectedTick(tk)
    setScoreDraft(String(tk.raw_score != null ? tk.raw_score : Math.min(10, Math.max(0, Math.abs(tk.delta)))))
    setReasonDraft('')
  }
  const submitTick = async (e) => {
    e.preventDefault()
    if (!selectedTick || !onOverride || scoreDraft === '') return
    const num = Number(scoreDraft)
    if (!Number.isFinite(num) || num < 0 || num > 10) return
    const ok = await onOverride({
      item_id: selectedTick.item_id,
      score: num,
      reason: reasonDraft.trim(),
      title: selectedTick.title,
      gateway: selectedTick.gw
    })
    if (ok) setSelectedTick(null)
  }

  return h('div', { className: 'hermes-tp-breakdowns', 'data-panel-tab': 'breakdowns' },
    h('section', { className: 'hermes-tp-card', 'data-table': 'lanes' },
      h('div', { className: 'hermes-tp-chead' },
        h('h3', null, 'By-Lane Efficiency'),
        h('span', { className: 'hermes-tp-lbl' }, `Fleet · ${view.range} · in+out only`)),
      laneRows.length ? h('div', { className: 'hermes-tp-table-wrap' },
        h('table', { className: 'hermes-tp-table' },
          h('thead', null, h('tr', null, ['Lane', 'Tokens', 'Waste %', 'Merged PRs', 'Net Val', 'Val/Mtok'].map((label) => h('th', { key: label }, label)))),
          h('tbody', null, laneRows.map((row) => h('tr', { key: row.lane, 'data-lane-row': row.lane },
            h('td', null, row.lane || '\u2013'),
            h('td', { className: 'is-num' }, fmt(finiteMetric(row.tokens))),
            h('td', { className: 'is-num' }, finiteMetric(row.waste_token_share_pct) == null ? '\u2013' : `${fmt(row.waste_token_share_pct)}%`),
            h('td', { className: 'is-num' }, fmt(finiteMetric(row.merged_prs))),
            h('td', { className: `is-num ${row.net_value < 0 ? 'is-neg' : row.net_value > 0 ? 'is-pos' : ''}` }, fmtSigned(finiteMetric(row.net_value))),
            h('td', { className: 'is-num' }, fmtSigned(finiteMetric(row.val_per_mtok))))))))
        : h('div', { className: 'hermes-tp-note' }, 'Lane efficiency unavailable (no ledger data)')),
    h('section', { className: 'hermes-tp-card', 'data-table': 'token-sinks' },
      h('div', { className: 'hermes-tp-chead' },
        h('h3', null, 'Top Token Sinks (24h)'),
        h('span', { className: 'hermes-tp-lbl' }, 'Fleet · nonpositive value first · in+out only')),
      sinks.length ? h('div', { className: 'hermes-tp-table-wrap' },
        h('table', { className: 'hermes-tp-table' },
          h('thead', null, h('tr', null, ['Card', 'Lane', 'Tokens', 'Runs', 'Net Val', 'Status'].map((label) => h('th', { key: label }, label)))),
          h('tbody', null, sinks.map((row) => h('tr', { key: row.card_id, 'data-sink-row': row.card_id },
            h('td', null, h('button', {
              type: 'button', className: 'hermes-tp-btn is-quiet', disabled: !onOverride || overrideBusy,
              title: `${row.card_id} · ${row.failed_runs ?? 'unknown'} failed runs · inspect / override`,
              onClick: () => {
                setSelectedTick({ ...row, id: row.card_id, item_id: row.item_id || `card:${row.card_id}`, delta: row.net_value, gw: row.gateway })
                setScoreDraft(''); setReasonDraft('')
              }
            }, row.title || row.card_id)),
            h('td', null, row.lane || '\u2013'),
            h('td', { className: 'is-num' }, fmt(finiteMetric(row.total_tokens))),
            h('td', { className: 'is-num' }, fmt(finiteMetric(row.run_count))),
            h('td', { className: `is-num ${row.net_value < 0 ? 'is-neg' : row.net_value > 0 ? 'is-pos' : ''}` }, fmtSigned(finiteMetric(row.net_value))),
            h('td', null, row.status || '\u2013'))))))
        : h('div', { className: 'hermes-tp-note' }, sinkStatus || (sinkPayload?.waste_token_share_pct == null ? 'Token sinks unavailable (no ledger data)' : 'No token sinks in the last 24h'))),
    h('section', { className: 'hermes-tp-card', 'data-table': 'gateways' },
      h('div', { className: 'hermes-tp-chead' },
        h('h3', null, `Gateways · ${view.range}`),
        h('span', { className: 'hermes-tp-lbl' }, 'click row to filter'),
        (filter.solo || filter.hidden.length > 0)
          ? h('button', { type: 'button', className: 'hermes-tp-btn is-quiet hermes-tp-chead-right', onClick: () => setFilter(legendClick(filter, 'all')) }, 'Reset filter')
          : null),
      h('div', { className: 'hermes-tp-table-wrap' },
        h('table', { className: 'hermes-tp-table' },
          h('thead', null,
            h('tr', null,
              h('th', null, 'Gateway'),
              h('th', { className: 'is-num' }, 'Tokens'),
              h('th', { className: 'is-num' }, hasProductSplit ? 'Prod Cards' : 'Cards'),
              hasProductSplit ? h('th', { className: 'is-num' }, 'Meta %') : null,
              hasValue ? h('th', { className: 'is-num' }, 'Net Val') : null,
              h('th', { className: 'is-num' }, hasValue ? 'val/Mtok' : 'cards/Mtok'))),
          h('tbody', null,
            gwRows.map((r) => {
              const isSolo = filter.solo === r.gw
              const isHidden = filter.hidden.includes(r.gw)
              const effVal = hasValue ? r.valPerMtok : r.cardsPerMtok
              return h('tr', {
                key: r.gw,
                'data-gw-row': r.gw,
                tabIndex: 0,
                className: [isSolo ? 'is-solo' : '', isHidden ? 'is-off' : ''].join(' ').trim(),
                onClick: (e) => setFilter(legendClick(filter, r.gw, e.shiftKey)),
                onKeyDown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFilter(legendClick(filter, r.gw, e.shiftKey)) } }
              },
                h('td', null,
                  h('span', { className: 'hermes-tp-gwcell' },
                    h('span', { className: 'hermes-tp-sw', style: { background: colors[r.gw] } }),
                    h('span', null, r.gw))),
                h('td', { className: 'is-num' },
                  h('div', { className: 'hermes-tp-barcell' },
                    h('span', { className: 'hermes-tp-bar', style: { width: `${Math.max(2, Math.round(r.tokenSharePct))}%`, background: colors[r.gw] } }),
                    h('span', null, r.tokens == null ? '\u2013' : fmt(r.tokens)))),
                h('td', { className: 'is-num' }, fmt(r.prodCards)),
                hasProductSplit ? h('td', { className: `is-num${r.metaPct != null && r.metaPct >= 50 ? ' is-warn' : ''}` }, r.metaPct == null ? '\u2013' : `${Math.round(r.metaPct)}%`) : null,
                hasValue ? h('td', { className: `is-num ${r.netValue == null ? '' : r.netValue > 0 ? 'is-pos' : r.netValue < 0 ? 'is-neg' : ''}`.trim() }, r.netValue == null ? '\u2013' : fmtSigned(r.netValue)) : null,
                h('td', { className: `is-num ${hasValue && effVal != null ? (effVal > 0 ? 'is-pos' : effVal < 0 ? 'is-neg' : '') : ''}`.trim() }, effVal == null ? '\u2013' : (hasValue ? fmtSigned(effVal) : fmt(effVal))))
            }))))),
    h('section', { className: 'hermes-tp-card', 'data-table': 'models' },
      h('div', { className: 'hermes-tp-chead' },
        h('h3', null, `Models · ${view.range}`),
        h('span', { className: 'hermes-tp-lbl' }, view.cache ? 'in+out+cache' : 'in+out')),
      modelRows.length
        ? h('div', { className: 'hermes-tp-table-wrap' },
            h('table', { className: 'hermes-tp-table' },
              h('thead', null,
                h('tr', null,
                  h('th', null, 'Model'),
                  h('th', { className: 'is-num' }, 'Tokens'),
                  h('th', { className: 'is-num' }, 'Share'),
                  h('th', { className: 'is-num' }, `Avg /${view.unit}`),
                  h('th', { className: 'is-num' }, `Peak /${view.unit}`))),
              h('tbody', null,
                modelRows.map((r) => h('tr', { key: r.model, 'data-model-row': r.model },
                  h('td', null,
                    h('span', { className: 'hermes-tp-gwcell' },
                      h('span', { className: 'hermes-tp-sw', style: { background: modelColors[r.model] || '#7aa2ff' } }),
                      h('span', null, r.model))),
                  h('td', { className: 'is-num' },
                    h('div', { className: 'hermes-tp-barcell' },
                      h('span', { className: 'hermes-tp-bar', style: { width: `${Math.max(2, Math.round(r.sharePct))}%`, background: modelColors[r.model] || '#7aa2ff' } }),
                      h('span', null, fmt(r.tokens)))),
                  h('td', { className: 'is-num' }, `${Math.round(r.sharePct)}%`),
                  h('td', { className: 'is-num' }, fmt(r.avgRate)),
                  h('td', { className: 'is-num' }, fmt(r.peakRate)))))))
        : h('div', { className: 'hermes-tp-note' }, modelStatus || `No per-model data in ${view.range}`)),
    ticks.length || selectedTick ? h('section', { className: 'hermes-tp-card', 'data-table': 'events' },
      h('div', { className: 'hermes-tp-chead' },
        h('h3', null, 'Recent Scored Value Events'),
        h('span', { className: 'hermes-tp-lbl' }, onOverride ? 'click to override score' : `latest ${ticks.length}`)),
      h('div', { className: 'hermes-tp-evlist' },
        ticks.map((tk) => h('div', {
          key: tk.id, className: `hermes-tp-evrow${selectedTick?.id === tk.id ? ' is-selected' : ''}`,
          'data-event-row': tk.id,
          role: onOverride ? 'button' : undefined,
          tabIndex: onOverride ? 0 : undefined,
          onClick: onOverride ? () => openTick(tk) : undefined,
          onKeyDown: onOverride ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openTick(tk) } } : undefined
        },
          h('span', { className: `hermes-tp-evdelta ${tk.delta >= 0 ? 'is-pos' : 'is-neg'}` }, fmtSigned(tk.delta)),
          h('div', { className: 'hermes-tp-evmain' },
            h('div', { className: 'hermes-tp-evtitle' }, tk.title || tk.item_id),
            tk.rationale ? h('div', { className: 'hermes-tp-evwhy' }, tk.rationale) : null),
          h('span', { className: 'hermes-tp-evmeta' }, `${tk.gw} · ${timeLabel(tk.t, view.range)}`)))),
      selectedTick ? h('form', { ref: editorRef, className: 'hermes-tp-vover', onSubmit: submitTick },
        h('div', { className: 'hermes-tp-vover-head' },
          h('strong', null, selectedTick.title || selectedTick.item_id),
          h('span', { className: 'hermes-tp-lbl' }, ` · ${selectedTick.item_id}`),
          h('span', { className: 'hermes-tp-lbl' }, ` (net value ${fmtSigned(selectedTick.delta)})`)),
        h('div', { className: 'hermes-tp-vover-row' },
          h('input', {
            type: 'number', min: 0, max: 10, step: 0.5, value: scoreDraft, disabled: overrideBusy,
            'aria-label': 'Override score (0 to 10)', className: 'hermes-tp-vscore',
            onChange: (e) => setScoreDraft(e.target.value)
          }),
          h('input', {
            type: 'text', value: reasonDraft, disabled: overrideBusy, placeholder: 'Why? (saved for future scoring)',
            'aria-label': 'Override reason', className: 'hermes-tp-vreason',
            onChange: (e) => setReasonDraft(e.target.value)
          }),
          h('button', { type: 'submit', className: 'hermes-tp-btn', disabled: overrideBusy || scoreDraft === '' }, overrideBusy ? 'Saving…' : 'Save'),
          h('button', { type: 'button', className: 'hermes-tp-btn is-quiet', 'aria-label': 'Cancel override', onClick: () => setSelectedTick(null) }, '\u00d7')),
        overrideError ? h('div', { className: 'hermes-tp-note hermes-tp-warn', role: 'alert' }, overrideError) : null) : null) : null)
}

const PANEL_TABS = [['overview', 'Overview'], ['breakdowns', 'Breakdowns'], ['controls', 'Controls']]

// Hermes's own context compression/session rotation and the external Antigravity (agy-sweeper) supervisor are separate
// systems that happen to share one /v1/sweeper payload, so each gets its own card: one never hides the other's outage.
const SWEEPER_SOURCES = {
  hermes: {
    chart: 'compression',
    title: 'Hermes Compression',
    aria: 'Hermes context compression and session rotation',
    modes: [['combined', 'Both'], ['tokens', 'Tokens'], ['activity', 'Events']],
    actions: [
      ['hermes_compaction', 'Compact', '#d982f0'],
      ['session_rotate', 'Session rotate', '#5fd4e6']
    ],
    tokens: [
      ['hermes_compacted', 'Compacted', '#d982f0'],
      ['hermes_rotated', 'Rotated', '#5fd4e6']
    ],
    sweeps: false,
    staged: false
  },
  agy: {
    chart: 'agy-sweeper',
    title: 'Antigravity Sweeper',
    aria: 'Antigravity agy-sweeper activity',
    modes: [['combined', 'Both'], ['tokens', 'Tokens'], ['activity', 'Sweeps']],
    actions: [
      ['prestage_handoff', 'Handoff', '#7aa2ff'],
      ['auto_resume_transient', 'Resume', '#3ddc97'],
      ['completion_nudge', 'Nudge', '#f59e0b'],
      ['auto_rotate_session', 'Rotate', '#c9d36a'],
      ['model_fallback_503', '503 fallback', '#ef7b7b']
    ],
    tokens: [['agy_rotated', 'Rotated', '#3ddc97']],
    sweeps: true,
    staged: true
  }
}
const SWH = 114
const sumArr = (a) => (a || []).reduce((acc, v) => acc + (v || 0), 0)

// True when the payload carries any Antigravity sweeper signal; a host that never ran agy-sweeper shows no card.
export function hasAgySweeper(sweeper) {
  if (!validSweeper(sweeper)) return false
  const sum = sweeper.summary || {}
  if (sum.agy_up || (sum.sweeps_total || 0) > 0 || (sum.agy_prestaged_tokens || 0) > 0) return true
  if ((sweeper.sweeps || []).some((v) => v > 0)) return true
  return SWEEPER_SOURCES.agy.actions.some(([k]) => (sweeper.actions?.[k] || []).some((v) => v > 0)) ||
    SWEEPER_SOURCES.agy.tokens.some(([k]) => (sweeper.tokens?.[k] || []).some((v) => v > 0))
}

function sweeperKpis(source, sweeper, view) {
  const sum = sweeper.summary || {}
  const tile = (key, label, val, sub, pos = false) => h('div', { key, className: 'hermes-tp-swkpi', 'data-swkpi': key },
    h('span', { className: 'hermes-tp-kpi-lbl' }, label),
    h('span', { className: `hermes-tp-swkpi-val${pos ? ' is-pos' : ''}` }, val),
    h('span', { className: 'hermes-tp-kpi-sub' }, sub))
  if (source === 'hermes') {
    const comp = sumArr(sweeper.tokens?.hermes_compacted)
    const rot = sumArr(sweeper.tokens?.hermes_rotated)
    const compSess = sum.hermes_compaction_sessions_affected || 0
    const rotSess = sum.hermes_rotation_sessions_affected || 0
    const events = sumArr(sweeper.actions?.hermes_compaction) + sumArr(sweeper.actions?.session_rotate)
    return [
      tile('compacted', 'Reclaimed', `${fmt(comp + rot)} tok`, `${fmt(comp)} compact \u00b7 ${fmt(rot)} rotate`, true),
      tile('events', 'Events', String(Math.round(events)), `in ${view.range} \u00b7 ${sum.compactions_total ?? 0}c / ${sum.rotations_total ?? 0}r all-time`),
      tile('sessions', 'Sessions Affected', `${compSess + rotSess}`, `${compSess} compact \u00b7 ${rotSess} rotate`),
      tile('hits', 'Hits / Session', sum.hermes_hits_avg != null ? `avg ${Number(sum.hermes_hits_avg).toFixed(1)}` : '0', `max ${sum.hermes_hits_max || 0}x`)
    ]
  }
  const up = !!sum.agy_up
  const agyActions = SWEEPER_SOURCES.agy.actions.reduce((acc, [k]) => acc + sumArr(sweeper.actions?.[k]), 0)
  return [
    tile('status', 'Status', up ? 'Up' : 'Down',
      sum.last_sweep_duration_s ? `last sweep ${Number(sum.last_sweep_duration_s).toFixed(1)}s` : 'no recent sweep', up),
    tile('cadence', 'Sweep Cadence',
      sum.sweep_interval_s ? `every ${Math.round(sum.sweep_interval_s)}s` : (sum.sweeps_in_window > 0 ? `${fmt(sum.sweeps_in_window)} sweeps` : '\u2013'),
      `${fmt(sum.sweeps_in_window ?? 0)} in ${view.range} \u00b7 ${sum.sessions_monitored ?? 0} live`),
    tile('sessions', 'Sessions Affected', `${sum.agy_sessions_affected ?? 0}`, `${Math.round(agyActions)} actions in ${view.range}`),
    tile('hits', 'Hits / Session', sum.agy_hits_avg != null ? `avg ${Number(sum.agy_hits_avg).toFixed(1)}` : '0', `max ${sum.agy_hits_max || 0}x`)
  ]
}

export function SweeperChart({ sweeper, view, source = 'hermes', syncIdx = null, onSyncIdx = null }) {
  const [mode, setMode] = useState('combined')
  const [hover, setHover] = useState(null)
  if (!validSweeper(sweeper) || !sweeper.has_series) return null
  const spec = SWEEPER_SOURCES[source] || SWEEPER_SOURCES.hermes

  const t0 = sweeper.since, bs = sweeper.bucket_s
  const sweeps = spec.sweeps ? (sweeper.sweeps || []) : []
  const len = Math.max((sweeper.sweeps || []).length, 2)
  const sum = sweeper.summary || {}
  const x = (i) => (i / Math.max(len - 1, 1)) * W
  const topPad = 14, botPad = 16
  const mid = SWH - botPad
  const series = (specs, from) => specs
    .map(([k, label, color]) => ({ key: k, label, color, v: Array.from({ length: len }, (_, i) => from?.[k]?.[i] || 0) }))
    .filter((s) => s.v.some((v) => v > 0))

  const tokLayers = series(spec.tokens, sweeper.tokens)
  const tokSavedBucket = Array.from({ length: len }, (_, i) => tokLayers.reduce((acc, s) => acc + s.v[i], 0))
  const tokPrestaged = Array.from({ length: len }, (_, i) => (spec.staged ? sweeper.tokens?.agy_prestaged?.[i] || 0 : 0))
  const actionSeries = series(spec.actions, sweeper.actions)
  const actionTotal = Array.from({ length: len }, (_, i) => actionSeries.reduce((acc, s) => acc + s.v[i], 0))

  const actMax = Math.max(...sweeps, ...actionTotal, 1)
  const tokMax = Math.max(...tokSavedBucket, ...tokPrestaged, 1)
  const yAct = (v) => mid - (v / actMax) * (mid - topPad)
  const yTok = (v) => mid - (v / tokMax) * (mid - topPad)
  const line = (arr, yFn) => arr.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('')

  const paths = []
  const stackArea = (layers, yFn, opacity) => {
    let base = new Array(len).fill(0)
    for (const l of layers) {
      const top = base.map((b, i) => b + (l.v[i] || 0))
      const d = 'M' + top.map((v, i) => `${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('L') + 'L' +
        base.map((_, j) => `${x(len - 1 - j).toFixed(1)},${yFn(base[len - 1 - j]).toFixed(1)}`).join('L') + 'Z'
      paths.push(h('path', { key: `sw-${l.key}`, d, fill: l.color, fillOpacity: opacity, 'data-sweeper-layer': l.key }))
      base = top
    }
  }
  const stagedLine = (w) => {
    if (tokPrestaged.some((v) => v > 0)) {
      paths.push(h('path', { key: 'pre-line', 'data-line': 'agy-prestaged', d: line(tokPrestaged, yTok), fill: 'none', stroke: VALUE_AMBER, strokeWidth: w, strokeDasharray: '3 3', vectorEffect: 'non-scaling-stroke' }))
    }
  }

  if (mode === 'tokens') {
    stackArea(tokLayers, yTok, 0.65)
    stagedLine(1.45)
  } else {
    if (sweeps.some((v) => v > 0)) {
      const dSw = line(sweeps, yAct)
      paths.push(h('path', { key: 'sw-area', d: `${dSw}L${x(len - 1).toFixed(1)},${mid.toFixed(1)}L${x(0).toFixed(1)},${mid.toFixed(1)}Z`, fill: '#7aa2ff', fillOpacity: 0.12 }))
      paths.push(h('path', { key: 'sw-line', 'data-line': 'sweeps', d: dSw, fill: 'none', stroke: '#7aa2ff', strokeOpacity: 0.72, strokeWidth: 1.3, vectorEffect: 'non-scaling-stroke' }))
    }
    stackArea(actionSeries, yAct, 0.78)
    if (mode === 'combined') {
      if (tokSavedBucket.some((v) => v > 0)) {
        paths.push(h('path', { key: 'tok-saved-line', 'data-line': 'tokens-reclaimed', d: line(tokSavedBucket, yTok), fill: 'none', stroke: VALUE_GREEN, strokeWidth: 1.75, vectorEffect: 'non-scaling-stroke' }))
      }
      stagedLine(1.35)
    }
  }

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (!r.width) return
    const i = Math.round(((e.clientX - r.left) / r.width) * (len - 1))
    const vh = typeof window === 'undefined' ? 0 : window.innerHeight || 0
    const upDir = vh > 0 && r.top + r.height / 2 > vh / 2
    if (i >= 0 && i < len) {
      setHover({ i, px: e.clientX - r.left, w: r.width, up: upDir })
      onSyncIdx?.(i)
    } else {
      setHover(null)
      onSyncIdx?.(null)
    }
  }
  const onLeave = () => { setHover(null); onSyncIdx?.(null) }
  const activeIdx = hover ? hover.i : (syncIdx != null && syncIdx >= 0 && syncIdx < len ? syncIdx : null)
  const ticksAxis = [0, Math.floor(len / 2), len - 1]
  const actLabel = spec.sweeps ? 'sweeps/actions' : 'events'

  const headline = source === 'hermes'
    ? [fmt((sum.hermes_compacted_tokens_total ?? 0) + (sum.hermes_rotated_tokens_total ?? 0)), 'tok saved']
    : [fmt(sum.agy_prestaged_tokens ?? 0), `tok staged (${sum.agy_prestaged_handoffs || 0})`]

  return h('section', { className: 'hermes-tp-chart hermes-tp-card hermes-tp-swchart', 'data-chart': spec.chart },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, spec.title),
      h('span', { className: 'hermes-tp-now' },
        h('span', { className: `hermes-tp-big${source === 'hermes' ? ' is-pos' : ''}`, 'data-now': `${spec.chart}-headline` }, headline[0]),
        h('span', { className: 'hermes-tp-lbl' }, headline[1])),
      source === 'agy' && !sum.agy_up ? h('span', { className: 'hermes-tp-ovbadge', 'data-sweeper-down': '' }, 'down') : null,
      source === 'agy' && (sum.agy_rotated_tokens_total || 0) > 0 ? h('span', { className: 'hermes-tp-ovbadge', 'data-sweeper-rotated': '' },
        `${fmt(sum.agy_rotated_tokens_total)} rotated`) : null,
      h('span', { className: 'hermes-tp-chead-right' },
        h('span', { className: 'hermes-tp-grafinline' }, h(GrafanaLink, { uid: SWEEPER_GRAFANA_UID, label: 'Grafana ↗' })),
        h(Seg, { label: `${spec.title} chart mode`, value: mode, options: spec.modes.map(([k]) => k), onPick: setMode, render: (k) => spec.modes.find(([id]) => id === k)?.[1] || k }))),
    h('div', { className: 'hermes-tp-swkpis', 'data-slot': 'sweeper-kpis' }, sweeperKpis(source, sweeper, view)),
    h('div', { className: 'hermes-tp-plot', onMouseMove: onMove, onMouseLeave: onLeave },
      h('svg', { viewBox: `0 0 ${W} ${SWH}`, preserveAspectRatio: 'none', height: SWH, width: '100%', role: 'img', 'aria-label': spec.aria },
        h('line', { x1: 0, x2: W, y1: topPad + (mid - topPad) * 0.5, y2: topPad + (mid - topPad) * 0.5, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: mid, y2: mid, stroke: 'var(--ui-stroke-secondary, #2a2f39)' }),
        paths,
        h('text', { x: 2, y: 11, className: 'hermes-tp-axis' },
          mode === 'tokens' ? `tokens \u2191 peak ${fmt(tokMax)}` : `${actLabel} \u2191 peak ${fmt(actMax)}`),
        mode === 'combined' && tokMax > 1 ? h('text', { x: W - 2, y: 11, textAnchor: 'end', className: 'hermes-tp-axis hermes-tp-axis-amber' },
          `tok peak ${fmt(tokMax)}`) : null,
        activeIdx != null ? h('line', { x1: x(activeIdx), x2: x(activeIdx), y1: 0, y2: SWH - 12, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 0.9, strokeDasharray: hover ? undefined : '2 2' }) : null),
      h('div', { className: 'hermes-tp-ticks' }, ticksAxis.map((i, idx) => h('span', { key: idx }, timeLabel(t0 + i * bs, view.range)))),
      hover ? h('div', {
        className: 'hermes-tp-tip', role: 'tooltip',
        style: {
          ...(hover.px > hover.w / 2 ? { right: `${hover.w - hover.px + 10}px` } : { left: `${hover.px + 10}px` }),
          ...(hover.up ? { bottom: '16px' } : { top: '4px' })
        }
      },
        h('div', { className: 'hermes-tp-tiptime' }, `${timeLabel(t0 + hover.i * bs, view.range)} (${bs / 60}m)`),
        spec.sweeps ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: '#7aa2ff' } }),
          h('span', null, 'Sweeps'),
          h('span', { className: 'hermes-tp-num' }, fmt(sweeps[hover.i] || 0))) : null,
        actionSeries.filter((s) => s.v[hover.i] > 0).map((s) => h('div', { key: s.key, className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: s.color } }),
          h('span', null, s.label),
          h('span', { className: 'hermes-tp-num' }, fmt(s.v[hover.i])))),
        tokSavedBucket[hover.i] > 0 ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: VALUE_GREEN } }),
          h('span', null, 'Tokens reclaimed'),
          h('span', { className: 'hermes-tp-num is-pos' }, fmt(tokSavedBucket[hover.i]))) : null,
        tokPrestaged[hover.i] > 0 ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: VALUE_AMBER } }),
          h('span', null, 'Pre-staged'),
          h('span', { className: 'hermes-tp-num' }, fmt(tokPrestaged[hover.i]))) : null) : null),
    h('div', { className: 'hermes-tp-legend hermes-tp-sublegend', 'aria-label': `${spec.title} series legend` },
      spec.sweeps && mode !== 'tokens' ? h('span', { className: 'hermes-tp-bkey' }, h('span', { className: 'hermes-tp-sw', style: { background: '#7aa2ff' } }), 'Sweeps') : null,
      ...(mode !== 'tokens' ? actionSeries.map((s) => h('span', { key: s.key, className: 'hermes-tp-bkey' },
        h('span', { className: 'hermes-tp-sw', style: { background: s.color } }), s.label)) : []),
      mode !== 'activity' && tokLayers.length ? h('span', { className: 'hermes-tp-bkey' }, h('span', { className: 'hermes-tp-sw', style: { background: VALUE_GREEN } }), 'Tokens reclaimed') : null,
      mode !== 'activity' && tokPrestaged.some((v) => v > 0) ? h('span', { className: 'hermes-tp-bkey' },
        h('span', { className: 'hermes-tp-dash', style: { borderColor: VALUE_AMBER } }), 'Staged') : null))
}

// `payload` is the selected range's data, or null while it loads / after it failed (`status` says which); the
// previous range's data is never drawn under the new range's label. `frame` (the last good payload, any range)
// only supplies the gateway list for the legend, so the controls stay usable meanwhile.
export function Panel({ payload, frame = payload, status = null, modelPayload = null, modelFrame = null, modelStatus = null, modelFilter = { solo: null, hidden: [] }, setModelFilter, view, setView, filter, setFilter, onHoverRange, throttle = null, onLimit = null, limitBusy = false, throttleError = null, budget = null, burstPick = DEFAULT_BURST, setBurstPick = () => {}, onBurst = null, onEndBurst = null, burstError = null, valuePayload = null, sinkPayload = null, sinkStatus = null, sweeperPayload = null, onOverride = null, onCalibrationCandidates = null, overrideBusy = false, overrideError = null, activeTab, setActiveTab, grafanaLink = null }) {
  const [localTab, setLocalTab] = useState('overview')
  const rawTab = activeTab ?? localTab
  const pickTab = setActiveTab ?? setLocalTab
  const [syncIdx, setSyncIdx] = useState(null)
  useEffect(() => { setSyncIdx(null) }, [view.range, rawTab])

  const colors = useMemo(() => colorFor(frame.gateways), [frame.gateways])
  const gws = visibleGateways(frame.gateways, filter)
  const models = modelFrame?.models || modelPayload?.models || []
  const modelColors = useMemo(() => colorFor(models), [models.join(',')])
  const modelGws = visibleGateways(models, modelFilter)
  const set = (k) => (v) => setView({ ...view, [k]: v })
  // The limit counts in+out tokens over every gateway: it is only comparable with the unfiltered in+out chart.
  const filtered = view.by === 'model' ? !!modelFilter.solo || modelFilter.hidden.length > 0 : !!filter.solo || filter.hidden.length > 0
  const cap = view.cache || filtered ? null : capRate(throttle, view.unit)
  const concurrency = throttle?.concurrency_guidance || payload?.concurrency_guidance || valuePayload?.concurrency_guidance || null
  const hasProductCards = Boolean(payload?.product_cards_out)
  const eff = useMemo(() => payload ? computeHistoricEfficiency(payload, valuePayload, gws, view) : null, [payload, valuePayload, gws.join(','), view.range, view.cache, view.unit])
  const scorecard = useMemo(() => payload && eff ? computeWindowScorecard(payload, valuePayload, gws, view, eff) : null, [payload, valuePayload, gws.join(','), view.range, view.cache, view.unit, eff])
  const ctlBadge = controlsBadge(throttle)
  const showControlsTab = Boolean(throttle || concurrency || budget)
  const visibleTabs = PANEL_TABS.filter(([id]) => id !== 'controls' || showControlsTab)
  const tab = rawTab === 'controls' && !showControlsTab ? 'overview' : rawTab

  const tokenGroupingToggle = h(Seg, { label: 'Token grouping', value: view.by || 'gateway', options: GROUPS, onPick: set('by') })

  return h('div', { className: 'hermes-tp', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-tp-top' },
      h('div', { className: 'hermes-tp-titlewrap' },
        h('h2', null, 'Efficiency & Throughput'),
        grafanaLink ? h('span', { className: 'hermes-tp-grafinline' }, grafanaLink) : null),
      h('div', { className: 'hermes-tp-ctl' },
        h(Seg, { label: 'Range', value: view.range, options: RANGES, onPick: set('range'), onHover: onHoverRange }),
        h(Seg, { label: 'Unit', value: view.unit, options: UNITS, onPick: set('unit'), render: (u) => '/' + u }),
        h(Seg, { label: 'Tokens', value: view.cache, options: [false, true], onPick: set('cache'), render: (c) => (c ? '+cache' : 'in+out') }))),
    h('div', { className: 'hermes-tp-tabs', role: 'tablist', 'aria-label': 'Throughput views' },
      visibleTabs.map(([id, label], idx) => h('button', {
        key: id, type: 'button', role: 'tab', 'data-tab': id,
        id: `hermes-tp-tab-${id}`,
        'aria-selected': tab === id,
        'aria-controls': `hermes-tp-panel-${id}`,
        className: `hermes-tp-tab${tab === id ? ' is-on' : ''}`,
        onClick: () => pickTab(id),
        onKeyDown: (e) => {
          if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
            e.preventDefault()
            const next = visibleTabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + visibleTabs.length) % visibleTabs.length]
            pickTab(next[0])
          }
        }
      },
        label,
        id === 'controls' && ctlBadge
          ? h('span', { className: `hermes-tp-tabbadge is-${ctlBadge.tone}`, 'data-controls-badge': '' }, ctlBadge.text)
          : null))),
    h('div', { role: 'tabpanel', id: `hermes-tp-panel-${tab}`, 'aria-labelledby': `hermes-tp-tab-${tab}` },
    tab === 'overview' ? [
      payload && scorecard ? h(Scorecard, { key: 'scorecard', scorecard }) : null,
      h('div', { key: 'gw-legend', className: 'hermes-tp-legend' },
        h('button', { type: 'button', 'data-gw': 'all', className: !filter.solo && !filter.hidden.length ? 'is-solo' : '', onClick: () => setFilter(legendClick(filter, 'all')) }, 'All gateways'),
        frame.gateways.map((g) => h('button', {
          key: g, type: 'button', 'data-gw': g,
          className: [filter.hidden.includes(g) ? 'is-off' : '', filter.solo === g ? 'is-solo' : ''].join(' ').trim(),
          onClick: (e) => setFilter(legendClick(filter, g, e.shiftKey))
        }, h('span', { className: 'hermes-tp-sw', style: { background: colors[g] } }), g)),
        h('span', { className: 'hermes-tp-hint' }, 'click = only \u00b7 \u21e7click = hide')),
      ...(payload ? [
        eff ? h(EfficiencyChart, { key: 'efficiency', eff, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        valuePayload ? h(ValueChart, { key: 'value', value: valuePayload, view, gws, colors, onOverride, onCalibrationCandidates, overrideBusy, overrideError, syncIdx, onSyncIdx: setSyncIdx }) : null,
        ...(view.by === 'model' ? [
          modelPayload ? h(Chart, {
            key: 'tokens-model', id: 'tokens', title: 'Tokens by model', up: 'tokens',
            upLabel: view.cache ? 'in+out+cache' : 'in+out',
            payload: modelPayload, view, gws: modelGws, colors: modelColors, cap,
            syncIdx, onSyncIdx: setSyncIdx, headerRight: tokenGroupingToggle
          },
            h('div', { className: 'hermes-tp-legend hermes-tp-sublegend', 'aria-label': 'Models' },
              h('button', { type: 'button', onClick: () => setModelFilter(legendClick(modelFilter, 'all')) }, 'All models'),
              models.map((m) => h('button', {
                key: m, type: 'button', 'data-model': m,
                className: [modelFilter.hidden.includes(m) ? 'is-off' : '', modelFilter.solo === m ? 'is-solo' : ''].join(' ').trim(),
                onClick: (e) => setModelFilter(legendClick(modelFilter, m, e.shiftKey))
              }, h('span', { className: 'hermes-tp-sw', style: { background: modelColors[m] } }), m))))
            : h('section', { key: 'model-pending', className: 'hermes-tp-chart hermes-tp-card' },
                h('div', { className: 'hermes-tp-chead' }, h('h3', null, 'Tokens by model'), h('span', { className: 'hermes-tp-chead-right' }, tokenGroupingToggle)),
                h('div', { className: 'hermes-tp-note hermes-tp-pending', role: 'status' }, modelStatus || `Loading models ${view.range}…`))
        ] : [
          h(Chart, {
            key: 'tokens', id: 'tokens', title: 'Tokens', up: 'tokens',
            upLabel: view.cache ? 'in+out+cache' : 'in+out',
            payload, view, gws, colors, cap,
            syncIdx, onSyncIdx: setSyncIdx, headerRight: tokenGroupingToggle
          })
        ]),
        sweeperPayload?.has_series ? h(SweeperChart, { key: 'compression', source: 'hermes', sweeper: sweeperPayload, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        sweeperPayload?.has_series && hasAgySweeper(sweeperPayload) ? h(SweeperChart, { key: 'agy-sweeper', source: 'agy', sweeper: sweeperPayload, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        h(Chart, {
          key: 'cards',
          id: 'cards',
          title: hasProductCards ? 'Product Cards' : 'Cards',
          up: hasProductCards ? 'product_cards_in' : 'cards_in',
          down: hasProductCards ? 'product_cards_out' : 'cards_out',
          upLabel: hasProductCards ? 'product created' : 'created',
          downLabel: hasProductCards ? 'product done' : 'done',
          overheadMetric: hasProductCards ? 'overhead_cards_out' : null,
          overheadSummary: hasProductCards ? payload.product_summary : null,
          payload, view, gws, colors, syncIdx, onSyncIdx: setSyncIdx
        }),
        h(Chart, { key: 'sessions', id: 'sessions', title: 'Sessions', up: 'sess_in', down: 'sess_out', upLabel: 'new', downLabel: 'ended', payload, view, gws, colors, syncIdx, onSyncIdx: setSyncIdx }),
        h('div', { className: 'hermes-tp-foot', key: 'foot' }, `Scorecard = full ${view.range} window (trends = 2nd half vs 1st half); chart rates = last ${nowWindow(view.range)} min; ${payload.bucket_s / 60} min buckets.`)
      ] : [h('div', { className: 'hermes-tp-note hermes-tp-pending', key: 'pending', role: 'status' }, status || `Loading ${view.range}\u2026`)])
    ] : tab === 'breakdowns' ? [
      payload
        ? h(BreakdownsView, { key: 'breakdowns', payload, valuePayload, sinkPayload, sinkStatus, modelPayload, modelStatus, view, filter, setFilter, colors, modelColors, onOverride, overrideBusy, overrideError })
        : h('div', { key: 'pending', className: 'hermes-tp-note hermes-tp-pending', role: 'status' }, status || `Loading ${view.range}\u2026`)
    ] : [
      h('div', { key: 'controls', className: 'hermes-tp-controls-tab', 'data-panel-tab': 'controls' },
        throttle ? h(TokenTiles, { throttle, unit: view.unit, onLimit, busy: limitBusy, error: throttleError, budget, pick: burstPick, setPick: setBurstPick, onBurst, onEndBurst, burstError }) : null,
        concurrency ? h(ConcurrencyGuidance, { guidance: concurrency }) : null,
        budget ? h(ForecastSection, { budget, throttle, pick: burstPick, defaultOpen: true }) : null,
        !throttle && !concurrency && !budget ? h('div', { className: 'hermes-tp-note hermes-tp-pending' }, 'No spend controls or budget data reported by this gateway.') : null)
    ]))
}

function useVisible() {
  const [visible, setVisible] = useState(() => globalThis.document?.visibilityState !== 'hidden')
  useEffect(() => {
    const f = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', f)
    return () => document.removeEventListener('visibilitychange', f)
  }, [])
  return visible
}

// The chip's right-click menu: what limits spend (Budget, Limit… opens the panel, No limit) and a raise of the budget
// (2× or 3× for an hour, or End while one runs). The same actions as the panel; nothing to show until the limit loads.
export function ChipMenu({ throttle, failed = false, busy = false, error = null, onLimit, onBurst, onEndBurst, openPanel }) {
  if (!throttle) return h(ContextMenuItem, { disabled: true, 'data-menu': 'loading' }, failed ? 'Limit unavailable' : 'Loading the limit\u2026')
  const choice = limitChoice(throttle)
  const now = Date.now() / 1000
  const burst = throttle.burst?.active ? throttle.burst : null
  const canRaise = throttle.mode === 'auto' && !pacingIsOff(throttle) && !!onBurst
  const own = typeof throttle.user_cap_per_s === 'number' ? ` (${fmt(throttle.user_cap_per_s * 60)}/min)` : ''
  return [
    error ? h(ContextMenuItem, { key: 'err', disabled: true, 'data-menu': 'error', className: 'hermes-tp-warn' }, `\u26a0 ${error}`) : null,
    budgetOffered(throttle) ? h(ContextMenuCheckboxItem, { key: 'budget', disabled: busy, checked: choice === 'budget', 'data-menu': 'budget', onSelect: () => choice !== 'budget' && onLimit?.('budget', null) }, 'Budget') : null,
    h(ContextMenuCheckboxItem, { key: 'limit', checked: choice === 'limit', 'data-menu': 'limit', onSelect: openPanel }, `Limit${choice === 'limit' ? own : ''}…`),
    h(ContextMenuCheckboxItem, { key: 'no_limit', disabled: busy, checked: choice === 'no_limit', 'data-menu': 'no_limit', onSelect: () => choice !== 'no_limit' && onLimit?.('no_limit', null) }, 'No limit'),
    burst || canRaise ? h(ContextMenuSeparator, { key: 'sep' }) : null,
    burst ? h(ContextMenuItem, { key: 'end', 'data-menu': 'end-raise', onSelect: () => onEndBurst?.() }, `End raise (${burstText(burst, now)})`) : null,
    !burst && canRaise ? h(ContextMenuItem, { key: 'r2', 'data-menu': 'raise-2', onSelect: () => onBurst({ factor: 2, hours: 1 }) }, 'Raise 2× for 1 h') : null,
    !burst && canRaise ? h(ContextMenuItem, { key: 'r3', 'data-menu': 'raise-3', onSelect: () => onBurst({ factor: 3, hours: 1 }) }, 'Raise 3× for 1 h') : null
  ]
}

export function Throughput({ ctx, placement = 'bar' }) {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef(null), panelRef = useRef(null)
  useEffect(() => {
    if (!open) return
    // Radix's document pointerdown bookkeeping can miss a bubbling event stopped by
    // the titlebar button (including portaled panel events). Capture the actual outside
    // click, without dismissing on focus/movement or treating the button's padding as outside.
    const outside = (e) => {
      const trigger = triggerRef.current?.closest('button') || triggerRef.current
      if (!trigger?.contains(e.target) && !panelRef.current?.contains(e.target)) setOpen(false)
    }
    document.addEventListener('click', outside, true)
    return () => document.removeEventListener('click', outside, true)
  }, [open])
  const [menuOpen, setMenuOpen] = useState(false)
  const [activeTab, setActiveTab] = useState('overview')
  const [view, setViewState] = useState(loadView)
  const [filter, setFilter] = useState({ solo: null, hidden: [] })
  const [modelFilter, setModelFilter] = useState({ solo: null, hidden: [] })
  const setView = (v) => { setViewState(v); saveView(v) }
  const visible = useVisible()
  const fetchRange = (range, by = 'gateway') => async () => {
    const body = await fleetRest(ctx, `/v1/series?range=${encodeURIComponent(range)}${by === 'model' ? '&by=model' : ''}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validSeries(body, by)) throw Error('Invalid throughput response')
    return body
  }
  const client = useQueryClient()
  // Push: the gateway's feed id (from the watch answer) and when its last push arrived.
  const feed = useRef(null)
  // This window's views as the gateway names them; a push that leaves one out (the gateway keeps the 4 most recently
  // watched views, and another window or a hover prefetch may have pushed ours out) is not trusted, and we re-watch.
  const want = useRef([])
  want.current = [`${view.range}|gateway`, ...(view.by === 'model' ? [`${view.range}|model`] : [])]
  const rewatch = useRef(() => {})
  const [liveAt, setLiveAt] = useState(-Infinity)
  const [clock, setClock] = useState(() => Date.now())
  const live = clock - liveAt < PUSH_TRUST_MS
  const poll = (on) => (visible && on ? (live ? SAFETY_MS : POLL_MS) : false)
  useEffect(() => {
    const subscribe = typeof ctx?.onEvent === 'function' ? ctx.onEvent : null
    const off = subscribe ? subscribe(SNAPSHOT_EVENT, (ev) => {
      const p = ev?.payload
      if (!p?.feed || p.feed !== feed.current) return // another gateway's, or before our watch answered
      applySnapshot(client, p)
      if (!pushCovers(p, want.current)) { rewatch.current(); return }
      const t = Date.now()
      setLiveAt(t); setClock(t)
    }) : null
    return () => { if (typeof off === 'function') off() }
  }, [ctx, client])
  useEffect(() => { // re-evaluate liveness while shown (so polling resumes when pushes stop)
    if (!visible) return undefined
    setClock(Date.now()) // shown again: judge liveness now, not at the next tick
    const t = setInterval(() => setClock(Date.now()), 15000)
    return () => clearInterval(t)
  }, [visible])
  const advisory = open || menuOpen
  useEffect(() => { // register this window's views; renewed every SAFETY_MS while shown
    if (!visible || typeof ctx?.onEvent !== 'function') return undefined // no event stream: pushes cannot reach us
    let gone = false
    const watch = async () => {
      const series = [{ range: view.range, by: 'gateway' }, ...(view.by === 'model' ? [{ range: view.range, by: 'model' }] : [])]
      try {
        const body = await fleetRest(ctx, '/v1/watch', { method: 'POST', body: { series, advisory }, timeoutMs: REQUEST_TIMEOUT_MS })
        if (gone || typeof body?.feed !== 'string') return
        feed.current = body.feed
        applySnapshot(client, body)
      } catch { /* an older gateway without /v1/watch: the polls below carry on */ }
    }
    let lastAt = -Infinity
    rewatch.current = () => { // at most every REWATCH_MS: two windows with different views must not ping-pong
      if (Date.now() - lastAt < REWATCH_MS) return
      lastAt = Date.now(); void watch()
    }
    rewatch.current()
    const t = setInterval(() => { lastAt = Date.now(); void watch() }, SAFETY_MS)
    return () => { gone = true; clearInterval(t); rewatch.current = () => {} }
  }, [ctx, client, visible, view.range, view.by, advisory])
  // Hovering a range button fetches it ahead of the click, so switching is usually instant.
  const fetchValueRange = (range) => async () => {
    const body = await fleetRest(ctx, `/v1/value?range=${encodeURIComponent(range)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validValue(body)) throw Error('Invalid value response')
    return body
  }
  const fetchSweeperRange = (range) => async () => {
    const body = await fleetRest(ctx, `/v1/sweeper?range=${encodeURIComponent(range)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validSweeper(body)) throw Error('Invalid sweeper response')
    return body
  }
  const query = useQuery({
    queryKey: ['throughput', 'series', view.range],
    queryFn: fetchRange(view.range),
    refetchInterval: poll(true),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const hasValueApi = !!query.data?.value_summary
  const hasSweeperApi = !!query.data?.sweeper_api
  const prefetch = (range) => {
    if (range !== view.range) {
      if (hasValueApi) client.prefetchQuery({ queryKey: valueQueryKey(range), queryFn: fetchValueRange(range), staleTime: 10000 }).catch(() => {})
      if (hasSweeperApi) client.prefetchQuery({ queryKey: sweeperQueryKey(range), queryFn: fetchSweeperRange(range), staleTime: 10000 }).catch(() => {})
      client.prefetchQuery({ queryKey: ['throughput', 'series', range], queryFn: fetchRange(range), staleTime: 10000 }).catch(() => {})
      if (view.by === 'model') client.prefetchQuery({ queryKey: ['throughput', 'series', range, 'model'], queryFn: fetchRange(range, 'model'), staleTime: 10000 }).catch(() => {})
    }
  }
  const valueQuery = useQuery({
    queryKey: valueQueryKey(view.range),
    queryFn: fetchValueRange(view.range),
    enabled: open && hasValueApi,
    refetchInterval: poll(open && hasValueApi),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const needSinks = open && activeTab === 'breakdowns' && hasValueApi
  const sinkQuery = useQuery({
    queryKey: valueQueryKey('24h'),
    queryFn: fetchValueRange('24h'),
    enabled: needSinks,
    refetchInterval: poll(needSinks),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const sinkPayload = !sinkQuery.isError && sinkQuery.data?.range === '24h' ? sinkQuery.data : null
  const sinkStatus = sinkQuery.error ? 'Token sinks (24h) unavailable: request failed' : !sinkPayload ? 'Loading token sinks (24h)…' : null
  const sweeperQuery = useQuery({
    queryKey: sweeperQueryKey(view.range),
    queryFn: fetchSweeperRange(view.range),
    enabled: open && hasSweeperApi,
    refetchInterval: poll(open && hasSweeperApi),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const onCalibrationCandidates = () => fleetRest(ctx, '/v1/value/calibration-candidates?limit=12', { timeoutMs: REQUEST_TIMEOUT_MS })
  const [overrideBusy, setOverrideBusy] = useState(false)
  const [overrideError, setOverrideError] = useState(null)
  const onOverride = async (body) => {
    setOverrideBusy(true)
    setOverrideError(null)
    try {
      await fleetRest(ctx, '/v1/value/override', { method: 'POST', body, timeoutMs: REQUEST_TIMEOUT_MS })
      client.invalidateQueries({ queryKey: ['throughput', 'value'] })
      client.invalidateQueries({ queryKey: ['throughput', 'series'] })
      return true
    } catch (e) {
      setOverrideError(String(e?.message || e).slice(0, 200))
      return false
    } finally {
      setOverrideBusy(false)
    }
  }
  const needModels = view.by === 'model' || (open && activeTab === 'breakdowns')
  const modelQuery = useQuery({
    queryKey: ['throughput', 'series', view.range, 'model'],
    queryFn: fetchRange(view.range, 'model'),
    enabled: needModels,
    refetchInterval: poll(needModels),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const throttleQuery = useQuery({
    queryKey: ['throughput', 'throttle'],
    queryFn: async () => {
      const body = await fleetRest(ctx, '/v1/throttle', { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.percent !== 'number') throw Error('Invalid throttle response')
      return body
    },
    enabled: open || menuOpen, refetchInterval: poll(open || menuOpen),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 5000
  })
  const [throttleError, setThrottleError] = useState(null)
  // Budget / Limit / No limit onto the backend: a limit is PUT /v1/throttle {cap_per_min}; Budget clears an own cap
  // and switches budget pacing on; No limit clears it and switches pacing off (PUT /v1/throttle/pacing).
  const putThrottle = async (path, body) => {
    const b = await fleetRest(ctx, path, { method: 'PUT', body, timeoutMs: REQUEST_TIMEOUT_MS })
    if (!b || typeof b.percent !== 'number') throw Error('Invalid throttle response')
    client.setQueryData(['throughput', 'throttle'], b)
    return b
  }
  const [limitBusy, setLimitBusy] = useState(false)
  const busyRef = useRef(false)
  const onLimit = async (choice, capPerMin) => {
    if (busyRef.current) return // one change at a time: a second click waits for the first to land
    busyRef.current = true
    setLimitBusy(true)
    let done = []
    try {
      // Decide from the limit as it is now, not from a cached copy (the menu may open on an old one).
      let t = (await throttleQuery.refetch()).data || throttleQuery.data
      if (!t) throw Error('limit unavailable')
      const own = typeof t.user_cap_per_s === 'number' || (t.mode === 'manual' && typeof t.cap_per_s === 'number') || (t.percent ?? 0) >= 100
      const state = pacingState(t)
      const budgetHere = budgetOffered(t) || state === 'on' || state === 'pending'
      if (choice === 'limit') { t = await putThrottle('/v1/throttle', { cap_per_min: capPerMin }); done.push('limit set') }
      else {
        if (own) { t = await putThrottle('/v1/throttle', { cap_per_min: null }); done.push('your cap cleared') }
        const off = pacingIsOff(t)
        // Pacing is only switched where a budget exists: on a fleet without a publisher an Off would fake one.
        if (choice === 'budget' && off) t = await putThrottle('/v1/throttle/pacing', { on: true })
        if (choice === 'no_limit' && !off && budgetHere) t = await putThrottle('/v1/throttle/pacing', { on: false })
      }
      client.invalidateQueries({ queryKey: ['throughput', 'budget'] })
      setThrottleError(null)
    } catch (e) {
      const msg = String(e?.message || e).slice(0, 200)
      setThrottleError(done.length ? `partly saved (${done.join(', ')}); the rest failed: ${msg}` : msg)
    } finally {
      busyRef.current = false
      setLimitBusy(false)
    }
  }
  const [burstPick, setBurstPick] = useState(DEFAULT_BURST)
  const [burstError, setBurstError] = useState(null)
  const auto = throttleQuery.data?.mode === 'auto'
  // The charts (history, curve, events) and the cost of the picked burst are two requests: changing the pick asks
  // only `projection_only`, which reads no series on the server.
  const budgetQuery = useQuery({
    queryKey: ['throughput', 'budget'],
    queryFn: async () => {
      const body = await fleetRest(ctx, '/v1/budget', { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.pools !== 'object' || !body.history) throw Error('Invalid budget response')
      return body
    },
    enabled: open && !!throttleQuery.data, refetchInterval: visible && open ? POLL_MS : false,
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const projectionQuery = useQuery({
    queryKey: ['throughput', 'budget', 'projection', burstPick.factor, burstPick.hours],
    queryFn: async () => {
      const q = `?factor=${encodeURIComponent(burstPick.factor)}&hours=${encodeURIComponent(burstPick.hours)}&projection_only=1`
      const body = await fleetRest(ctx, `/v1/budget${q}`, { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || !body.projection) throw Error('Invalid projection response')
      return body
    },
    enabled: open && auto && !!budgetQuery.data, refetchInterval: visible && open && auto ? POLL_MS : false,
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const budget = budgetQuery.data ? { ...budgetQuery.data, projection: projectionQuery.data?.projection ?? null } : null
  const changeBurst = async (opts) => {
    try {
      const body = await fleetRest(ctx, '/v1/throttle/burst', { ...opts, timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.percent !== 'number') throw Error('Invalid throttle response')
      client.setQueryData(['throughput', 'throttle'], body)
      client.invalidateQueries({ queryKey: ['throughput', 'budget'] })
      setBurstError(null)
    } catch (e) { setBurstError(String(e?.message || e).slice(0, 200)) }
  }
  const onBurst = (pick) => changeBurst({ method: 'PUT', body: { factor: pick.factor, hours: pick.hours } })
  const onEndBurst = () => changeBurst({ method: 'DELETE' })
  const lastModel = useRef(null)
  if (modelQuery.data) lastModel.current = modelQuery.data
  const modelPayload = modelQuery.data && !modelQuery.isPlaceholderData && modelQuery.data.range === view.range ? modelQuery.data : null
  const modelStatus = modelQuery.error
    ? `Models ${view.range} unavailable: ${String(modelQuery.error.message || modelQuery.error).slice(0, 200)}`
    : `Loading models ${view.range}…`
  useEffect(() => {
    const show = () => setOpen(true)
    const toggle = () => setOpen((value) => !value)
    window.addEventListener(SHOW_EVENT, show)
    window.addEventListener(TOGGLE_EVENT, toggle)
    return () => { window.removeEventListener(SHOW_EVENT, show); window.removeEventListener(TOGGLE_EVENT, toggle) }
  }, [])
  // The chip and the legend keep the last good payload (any range) through a range switch or a failed poll;
  // the charts draw only the selected range's own data.
  const last = useRef(null)
  if (query.data) last.current = query.data
  const frame = last.current
  const payload = query.data && !query.isPlaceholderData && query.data.range === view.range ? query.data : null
  const status = payload ? null : query.error
    ? `${view.range} unavailable: ${String(query.error.message || query.error).slice(0, 200)}`
    : `Loading ${view.range}\u2026`
  const valuePayload = valueQuery.data && !valueQuery.isPlaceholderData && valueQuery.data.range === view.range ? valueQuery.data : null
  const sweeperPayload = sweeperQuery.data && !sweeperQuery.isPlaceholderData && sweeperQuery.data.range === view.range ? sweeperQuery.data : null
  const n = frame ? chipNumbers(frame, view) : null
  const tokText = n ? fmtTok(n) : null
  const tokNote = n?.tokUnknown?.length ? ` (tokens not reported by ${n.tokUnknown.join(', ')})` : ''
  const cardNoun = n?.hasProductSplit ? 'prod cards' : 'cards'
  const valMtokPart = n && n.valPerMtok != null ? ` (${fmtSigned(n.valPerMtok)}/Mtok)` : ''
  const ceremonyPct = n?.ceremonyRatioPct ?? n?.overheadRatioPct ?? null
  const ceremonyLabel = n?.ceremonyRatioPct != null ? 'ceremony' : 'meta'
  const metaPart = ceremonyPct != null ? ` \u00b7 ${ceremonyLabel} ${Math.round(ceremonyPct)}%` : ''
  const label = n
    ? (n.val != null
        ? `${tokText} tok/${view.unit}${tokNote} \u00b7 ${fmt(n.cards)} ${cardNoun}/${view.unit} \u00b7 ${fmtSigned(n.val)} val/${view.unit}${valMtokPart}${metaPart}`
        : `${tokText} tok/${view.unit}${tokNote} \u00b7 ${fmt(n.cards)} ${cardNoun}/${view.unit}${n.valPerMtok != null ? ` \u00b7 ${fmtSigned(n.valPerMtok)} val/Mtok` : ''}${metaPart}`)
    : 'Throughput \u2026'
  const legacyChipTitle = n?.hasProductSplit
    ? `Net product value/Mtok, product cards done (Hermes/meta overhead excluded), and meta overhead ratio per ${{ s: 'second', m: 'minute', h: 'hour' }[view.unit]} (rate now)` +
      (n.overheadRatioPct != null ? ` \u00b7 meta overhead: ${Math.round(n.overheadRatioPct)}% (${n.overheadCardsTotal ?? 0} ov / ${n.productCardsTotal ?? 0} prod)` : '') +
      ' \u00b7 right-click: limit and raise'
    : 'Throughput: tokens, cards done and value per ' + { s: 'second', m: 'minute', h: 'hour' }[view.unit] + ' (rate now) \u00b7 right-click: limit and raise'
  const chipTitle = (n?.ceremonyRatioPct != null
    ? `Net value/Mtok · product / platform / ceremony: ${n.productCardsTotal ?? '\u2013'} / ${n.platformCardsTotal ?? '\u2013'} / ${n.ceremonyCardsTotal ?? '\u2013'} cards · ceremony ${Math.round(n.ceremonyRatioPct)}% · right-click: limit and raise`
    : legacyChipTitle) + ` · waste ${n?.wasteTokenSharePct == null ? '\u2013' : `${Math.round(n.wasteTokenSharePct)}%`} (1h tokens)`
  // In the titlebar the chip sits inside the titlebar tool's own <button>: render a span trigger, not a nested button.
  const inTitlebar = placement === 'titlebar'
  const chip = h(inTitlebar ? 'span' : 'button', { ref: triggerRef, ...(inTitlebar ? {} : { type: 'button' }), className: inTitlebar ? TB_CHIP : BAR, 'data-slot': 'throughput-chip', 'aria-label': `Show throughput: ${label}`, title: chipTitle },
    n ? h(Spark, { values: n.spark, kind: 'tokens' }) : null,
    n ? h('span', { className: `hermes-tp-chiptext${n.tokUnknown?.length ? ' is-partial' : ''}`, 'data-tok-unknown': n.tokUnknown?.length ? n.tokUnknown.join(' ') : undefined, title: tokNote ? `Token rate${tokNote}` : undefined }, `${tokText} tok/${view.unit}`) : null,
    n ? h('span', { className: 'hermes-tp-chipsep', 'aria-hidden': true }, ' \u00b7 ') : null,
    n ? h(Spark, { values: n.cardsSpark, kind: 'cards', className: 'hermes-tp-spark-cards' }) : null,
    n ? h('span', { className: 'hermes-tp-chiptext', 'data-chip-cards': '' }, `${fmt(n.cards)} ${cardNoun}/${view.unit}`) : h('span', { className: 'hermes-tp-chiptext' }, label),
    n && n.val != null ? h('span', { className: 'hermes-tp-chipsep', 'aria-hidden': true }, ' \u00b7 ') : null,
    n && n.val != null && n.valSpark ? h(Spark, { values: n.valSpark, kind: 'value', className: n.val < 0 ? 'hermes-tp-spark-val is-neg' : 'hermes-tp-spark-val' }) : null,
    n && n.val != null ? h('span', { className: 'hermes-tp-chiptext' }, `${fmtSigned(n.val)} val/${view.unit}`) : null,
    n && n.valPerMtok != null ? h('span', {
      className: `hermes-tp-chip-valmtok ${n.valPerMtok > 0 ? 'is-pos' : n.valPerMtok < 0 ? 'is-neg' : ''}`.trim(),
      'data-chip-val-mtok': ''
    }, n.val != null ? ` (${fmtSigned(n.valPerMtok)}/Mtok)` : ` \u00b7 ${fmtSigned(n.valPerMtok)} val/Mtok`) : null,
    n && ceremonyPct != null ? h('span', {
      className: `hermes-tp-chip-meta${ceremonyPct >= 75 ? ' is-warn' : ''}`,
      'data-chip-overhead': ''
    }, ` \u00b7 ${ceremonyLabel} ${Math.round(ceremonyPct)}%`) : null)
  // Portaled panel/menu events bubble through the titlebar button's React tree, not its DOM tree: stop them so
  // moving or acting inside the panel/menu never triggers the outer titlebar Tooltip or button handlers.
  const stop = (e) => e.stopPropagation()
  // Moving straight from the titlebar button into a portaled child stays inside the button's React tree, so React
  // skips TooltipTrigger's onPointerLeave; dismiss the trigger tooltip explicitly on portal entry.
  const leaveTriggerTip = inTitlebar ? (e) => {
    const btn = triggerRef.current?.closest('button')
    if (!btn || btn === triggerRef.current) return
    const fromBtn = e.relatedTarget instanceof Node && btn.contains(e.relatedTarget)
    const tipState = btn.getAttribute('data-state')
    if ((fromBtn || (tipState && tipState !== 'closed')) && typeof PointerEvent === 'function') {
      btn.dispatchEvent(new PointerEvent('pointerout', { bubbles: true, relatedTarget: document.body }))
    }
  } : undefined
  return h(Popover, { open, onOpenChange: setOpen },
    h(ContextMenu, { onOpenChange: setMenuOpen },
      h(ContextMenuTrigger, { asChild: true }, h(PopoverTrigger, { asChild: true }, chip)),
      h(ContextMenuContent, {
        className: 'hermes-tp-menu', 'data-slot': 'throughput-menu',
        onFocus: stop, onClick: stop, onPointerDown: stop, onPointerMove: stop, onPointerUp: stop,
        onPointerEnter: leaveTriggerTip
      },
        h(ChipMenu, { throttle: throttleQuery.data || null, failed: throttleQuery.isError && !throttleQuery.data, busy: limitBusy, error: throttleError || burstError, onLimit, onBurst, onEndBurst, openPanel: () => { setActiveTab('controls'); setOpen(true) } }))),
    h(PopoverContent, {
      ref: panelRef,
      'data-selectable-text': 'true',
      // Keep focus on the titlebar trigger; portal autofocus otherwise bubbles into its Tooltip.
      onOpenAutoFocus: (e) => e.preventDefault(),
      side: inTitlebar ? 'bottom' : 'top', align: 'end', sticky: 'always', 'aria-label': 'Throughput', className: 'hermes-tp-popover',
      onFocus: stop,
      onClick: stop,
      onPointerDown: stop,
      onPointerMove: stop,
      onPointerUp: stop,
      onPointerEnter: leaveTriggerTip,
      onKeyDown: (e) => { if (e.key !== 'Escape') e.stopPropagation() },
      // Close on an outside click (or Escape, or the chip), never because focus or the pointer moved away.
      onFocusOutside: (e) => e.preventDefault(),
      style: { width: 'min(740px, calc(100vw - 24px))', maxHeight: '84vh', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' }
    }, frame
      ? h(Panel, { payload, frame, status, modelPayload, modelFrame: lastModel.current, modelStatus, modelFilter, setModelFilter, onHoverRange: prefetch, view, setView, filter, setFilter, throttle: throttleQuery.data || null, onLimit, limitBusy, throttleError, budget, burstPick, setBurstPick, onBurst, onEndBurst, burstError, valuePayload, sinkPayload, sinkStatus, sweeperPayload, onOverride, onCalibrationCandidates, overrideBusy, overrideError, activeTab, setActiveTab, grafanaLink: h(GrafanaLink) })
      : [h(GrafanaLink, { key: 'grafana' }), h('div', { key: 'note', className: 'hermes-tp-note' }, query.error ? `Unavailable: ${String(query.error.message || query.error).slice(0, 200)}` : 'Loading\u2026')]))
}

// ── per-session value pill (composer.underside) ───────────────────────────────

const QUICK_SCORES = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

export function cardValueBadge(c) {
  if (!c || typeof c !== 'object') return { text: '\u2013', tone: 'muted' }
  if (c.status === 'settled' || c.settled_value != null) {
    const net = typeof c.net_delta === 'number' ? c.net_delta : Number(c.settled_value || 0)
    return {
      text: net === 0 ? '0' : fmtSigned(net),
      tone: net > 0 ? 'pos' : net < 0 ? 'neg' : 'muted'
    }
  }
  if (typeof c.net_delta === 'number' && c.net_delta < 0) {
    return {
      text: c.est_value != null ? `${fmtSigned(c.net_delta)} \u00b7 est ${fmt(c.est_value)}` : fmtSigned(c.net_delta),
      tone: 'neg'
    }
  }
  if (c.est_value != null) {
    return { text: `est ${fmt(c.est_value)}`, tone: 'est' }
  }
  return { text: '\u2013', tone: 'muted' }
}

function isOverheadLinkedCard(c) {
  return Boolean(
    c?.is_overhead
    || (c?.scorer_model === 'deterministic' && (c?.settled_value ?? 0) === 0 && (c?.net_delta ?? 0) === 0 && (c?.status === 'settled' || c?.status === 'skipped'))
  )
}

export function sessionValueSummary(detail) {
  if (!detail || typeof detail !== 'object') return { text: 'val \u2013', tone: 'muted', title: 'Session value (click to set 0\u201310)' }
  const item = detail.item
  const cards = Array.isArray(detail.linked_cards) ? detail.linked_cards : []
  if (cards.length > 0 && (!item || item.status === 'delegated' || (item.settled_value === 0 && item.scorer_model === 'deterministic'))) {
    const n = cards.length
    const noun = n === 1 ? 'card' : 'cards'
    if (typeof detail.linked_net_delta === 'number' && detail.linked_net_delta !== 0) {
      const estSuffix = typeof detail.linked_est_total === 'number' && detail.linked_est_total > 0
        ? ` (+${fmt(detail.linked_est_total)} est in flight)`
        : ''
      return {
        text: `val ${fmtSigned(detail.linked_net_delta)} \u00b7 ${n} ${noun}`,
        tone: detail.linked_net_delta > 0 ? 'pos' : 'neg',
        title: `Value captured by ${n} spawned ${noun}${estSuffix} (click to inspect or edit)`
      }
    }
    if (typeof detail.linked_est_total === 'number' && detail.linked_est_total > 0) {
      return {
        text: `est ${fmt(detail.linked_est_total)} \u00b7 ${n} ${noun}`,
        tone: 'est',
        title: `Estimated value across ${n} open ${noun} (click to edit)`
      }
    }
    const pendingCards = typeof detail.linked_pending_count === 'number'
      ? detail.linked_pending_count
      : cards.filter((c) => c?.status === 'pending').length
    if (pendingCards === 0 && cards.length > 0) {
      return {
        text: `val 0 \u00b7 ${n} ${noun}`,
        tone: 'muted',
        title: `${n} spawned ${noun} scored 0 (overhead/meta; click to inspect or override)`
      }
    }
    return { text: `val \u2013 \u00b7 ${n} ${noun}`, tone: 'muted', title: `${pendingCards || n} spawned ${noun} pending scoring (click to set)` }
  }
  if (item?.status === 'settled' && item.settled_value != null) {
    const net = typeof detail.net_delta === 'number' ? detail.net_delta : item.settled_value
    const tone = net < 0 ? 'neg' : item.settled_value > 0 ? 'pos' : 'muted'
    const text = net < 0 ? `val ${fmtSigned(net)}` : `val ${fmt(item.settled_value)}/10`
    return { text, tone, title: item.rationale ? `${text} \u2014 ${item.rationale} (click to edit)` : `${text} (click to edit)` }
  }
  if (item?.status === 'estimated' && item.est_value != null) {
    const text = `est ${fmt(item.est_value)}/10`
    return { text, tone: 'est', title: item.rationale ? `${text} \u2014 ${item.rationale} (click to edit)` : `${text} (click to edit)` }
  }
  return { text: 'val \u2013', tone: 'muted', title: 'Not scored yet (auto-scored within ~1 min, or click to set 0\u201310)' }
}

const _nullAtom = { get: () => null, subscribe: () => () => {} }

function useFocusedSessionId(explicit) {
  const st = sdk.host?.state
  const useV = typeof sdk.useValue === 'function' ? sdk.useValue : (a) => a?.get?.() ?? null
  const stored = useV(st?.focusedStoredSessionId || _nullAtom)
  const focused = useV(st?.focusedSessionId || _nullAtom)
  const active = useV(st?.activeSessionId || _nullAtom)
  if (explicit !== undefined) return explicit || null
  return stored || focused || active || null
}

export function SessionValuePill({ ctx, sessionId }) {
  const sid = useFocusedSessionId(sessionId)
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [targetId, setTargetId] = useState(null)
  const [showMeta, setShowMeta] = useState(false)
  const [scoreDraft, setScoreDraft] = useState('')
  const [reasonDraft, setReasonDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const pendingPolls = useRef(0)

  useEffect(() => {
    setOpen(false)
    setTargetId(null)
    setShowMeta(false)
    setError(null)
    pendingPolls.current = 0
  }, [sid])

  const query = useQuery({
    queryKey: valueItemQueryKey(sid || '_none'),
    queryFn: async () => {
      const body = await ctx.rest(`/v1/value/item?id=${encodeURIComponent(sid)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.item_id !== 'string') throw Error('Invalid value item response')
      const stillPending = (
        !body.found
        || body.item?.status === 'pending'
        || (body.linked_pending_count > 0)
      )
      if (stillPending) pendingPolls.current += 1
      else pendingPolls.current = 0
      return body
    },
    enabled: !!sid,
    refetchInterval: (q) => {
      const d = q?.state?.data
      if (!d || pendingPolls.current >= 4) return false
      const stillPending = (
        !d.found
        || d.item?.status === 'pending'
        || (d.linked_pending_count > 0)
      )
      if (!stillPending) return false
      return 3500
    },
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 15000
  })

  if (!sid) return null
  if (query.isError && !query.data) return null // older backend without /v1/value/item

  const detail = query.data || null
  const summary = sessionValueSummary(detail)
  const cards = Array.isArray(detail?.linked_cards) ? detail.linked_cards : []
  const sessionItemId = detail?.item_id || `session:${sid}`
  const activeTargetId = targetId || sessionItemId
  const activeCard = cards.find((c) => c.item_id === activeTargetId) || null
  const activeItem = activeCard || detail?.item || null
  const isDelegatedSessionTarget = !activeCard && (
    detail?.item?.status === 'delegated'
    || (cards.length > 0 && detail?.item?.settled_value === 0 && detail?.item?.scorer_model === 'deterministic')
  )

  const draftForObject = (tObj, isDelegatedRoot) => {
    if (!tObj || isDelegatedRoot) return ''
    const cur = tObj.settled_value ?? tObj.est_value
    return cur != null ? String(cur) : ''
  }

  const openEditor = (nextOpen) => {
    setOpen(nextOpen)
    setError(null)
    if (nextOpen) {
      const productOnly = cards.filter((c) => !isOverheadLinkedCard(c))
      const initTarget = (detail?.item?.status === 'delegated' && cards.length === 1)
        ? cards[0].item_id
        : (detail?.item?.status === 'delegated' && productOnly.length === 1 && cards.length <= 4)
          ? productOnly[0].item_id
          : sessionItemId
      setTargetId(initTarget)
      const pickedCard = cards.find((c) => c.item_id === initTarget) || null
      const tObj = pickedCard || detail?.item || null
      setScoreDraft(draftForObject(tObj, !pickedCard && detail?.item?.status === 'delegated'))
      setReasonDraft('')
    }
  }

  const pickTarget = (id) => {
    setTargetId(id)
    setError(null)
    const pickedCard = cards.find((c) => c.item_id === id) || null
    const tObj = pickedCard || detail?.item || null
    setScoreDraft(draftForObject(tObj, !pickedCard && detail?.item?.status === 'delegated'))
    setReasonDraft('')
  }

  const saveScore = async (rawScore) => {
    const num = Number(rawScore)
    if (!Number.isFinite(num) || num < 0 || num > 10) {
      setError('Score must be between 0 and 10')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await ctx.rest('/v1/value/override', {
        method: 'POST',
        body: {
          item_id: activeTargetId,
          score: num,
          reason: reasonDraft.trim(),
          title: activeItem?.title || undefined
        },
        timeoutMs: REQUEST_TIMEOUT_MS
      })
      client.invalidateQueries({ queryKey: valueItemQueryKey(sid) })
      client.invalidateQueries({ queryKey: ['throughput', 'value'] })
      client.invalidateQueries({ queryKey: ['throughput', 'series'] })
      setOpen(false)
    } catch (e) {
      setError(String(e?.message || e).slice(0, 200))
    } finally {
      setBusy(false)
    }
  }

  const onSubmit = (e) => {
    e.preventDefault()
    void saveScore(scoreDraft)
  }

  const productCards = cards.filter((c) => !isOverheadLinkedCard(c))
  const overheadCards = cards.length > productCards.length ? cards.filter((c) => isOverheadLinkedCard(c)) : []
  const collapseMeta = cards.length > 6 && productCards.length > 0 && overheadCards.length > 0
  const visibleCards = collapseMeta && !showMeta
    ? cards.filter((c) => !isOverheadLinkedCard(c) || c.item_id === activeTargetId)
    : cards
  const useListTargets = cards.length > 3
  const whyText = isDelegatedSessionTarget
    ? `Rolled up from ${cards.length} spawned ${cards.length === 1 ? 'card' : 'cards'} (${fmtSigned(detail?.linked_net_delta ?? 0)} net`
      + (detail?.linked_est_total > 0 ? `, est ${fmt(detail.linked_est_total)} open` : '')
      + (detail?.linked_pending_count > 0 ? `, ${detail.linked_pending_count} pending` : '')
      + '). Select a card below to calibrate it, or override the whole session.'
    : (activeItem?.rationale || '')

  return h('div', { className: 'hermes-tp-svwrap', 'data-slot': 'session-value' },
    h(Popover, { open, onOpenChange: openEditor },
      h(PopoverTrigger, { asChild: true },
        h('button', {
          type: 'button',
          className: `hermes-tp-svpill is-${summary.tone}`,
          'data-session-value-pill': summary.tone,
          title: summary.title,
          'aria-label': `Session value: ${summary.text}`
        }, summary.text)),
      h(PopoverContent, {
        side: 'top', align: 'start', sticky: 'always', collisionPadding: 12,
        className: 'hermes-tp-svpop', 'data-slot': 'session-value-popover',
        'data-selectable-text': 'true',
        onFocusOutside: (e) => e.preventDefault(),
        style: { width: 'min(380px, calc(100vw - 24px))', maxHeight: 'min(440px, calc(100vh - 96px))', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' }
      },
        h('div', { className: 'hermes-tp-svhead' },
          h('strong', null, activeCard ? activeCard.title : 'Session value'),
          activeItem?.scorer_model ? h('span', { className: 'hermes-tp-svtag' }, activeItem.scorer_model === 'human' ? 'manual' : activeItem.status) : null),
        whyText ? h('div', { className: 'hermes-tp-svwhy' }, whyText) : null,
        cards.length > 0 ? h('div', {
          className: `hermes-tp-svtargets${useListTargets ? ' is-list' : ''}`,
          role: 'group',
          'aria-label': 'Value target',
          'data-card-targets': String(visibleCards.length)
        },
          h('div', { className: 'hermes-tp-svtarget-bar' },
            h('button', {
              type: 'button',
              className: activeTargetId === sessionItemId ? 'is-on' : '',
              onClick: () => pickTarget(sessionItemId)
            }, `Session (${fmtSigned(detail?.linked_net_delta ?? 0)})`),
            collapseMeta ? h('button', {
              type: 'button',
              className: `hermes-tp-svmeta-toggle${showMeta ? ' is-on' : ''}`,
              'data-toggle-meta-cards': '',
              onClick: () => setShowMeta((v) => !v)
            }, showMeta ? `Hide ${overheadCards.length} meta` : `+${overheadCards.length} meta (0)`) : null),
          visibleCards.map((c) => {
            const badge = cardValueBadge(c)
            return h('button', {
              key: c.item_id, type: 'button',
              className: `hermes-tp-svcard${activeTargetId === c.item_id ? ' is-on' : ''}`,
              'data-card-target': c.item_id,
              title: `${c.task_id}: ${c.title || c.task_id}${c.rationale ? ` — ${c.rationale}` : ''}`,
              onClick: () => pickTarget(c.item_id)
            },
              useListTargets
                ? [
                    h('span', { key: 'id', className: 'hermes-tp-svcid' }, c.task_id.slice(0, 8)),
                    h('span', { key: 't', className: 'hermes-tp-svctitle' }, c.title || c.task_id),
                    h('span', { key: 'b', className: `hermes-tp-svcbadge is-${badge.tone}` }, badge.text)
                  ]
                : `${c.task_id.slice(0, 8)} (${badge.text})`)
          })) : null,
        h('div', { className: 'hermes-tp-svquick', role: 'group', 'aria-label': 'Quick score 0 to 10' },
          QUICK_SCORES.map((n) => h('button', {
            key: n, type: 'button', disabled: busy,
            className: Number(scoreDraft) === n && scoreDraft !== '' ? 'is-on' : '',
            onClick: () => setScoreDraft(String(n))
          }, String(n)))),
        h('form', { className: 'hermes-tp-vover-row', onSubmit },
          h('input', {
            type: 'number', min: 0, max: 10, step: 0.5, value: scoreDraft, disabled: busy,
            placeholder: '0–10', 'aria-label': 'Session score (0 to 10)', className: 'hermes-tp-vscore',
            onChange: (e) => setScoreDraft(e.target.value)
          }),
          h('input', {
            type: 'text', value: reasonDraft, disabled: busy,
            placeholder: 'Why? (calibrates auto-scorer)', 'aria-label': 'Score reason', className: 'hermes-tp-vreason',
            onChange: (e) => setReasonDraft(e.target.value)
          }),
          h('button', { type: 'submit', className: 'hermes-tp-btn', disabled: busy || scoreDraft === '' }, busy ? 'Saving\u2026' : 'Save')),
        error ? h('div', { className: 'hermes-tp-note hermes-tp-warn', role: 'alert' }, error) : null,
        !activeCard && Array.isArray(detail?.events) && detail.events.length > 0 ? h('div', { className: 'hermes-tp-svevs' },
          detail.events.slice(0, 4).map((ev) => h('div', { key: ev.id, className: 'hermes-tp-svev' },
            h('span', { className: ev.delta >= 0 ? 'is-pos' : 'is-neg' }, fmtSigned(ev.delta)),
            h('span', null, ev.rationale || ev.kind)))) : null)))
}

export const CSS = `
.hermes-tp-spark{color:var(--ui-green,#3ddc97);flex-shrink:0}
.hermes-tp-spark-cards{color:var(--ui-blue,#7aa2ff)}
.hermes-tp-spark-val{color:var(--ui-amber,#f59e0b)}
.hermes-tp-spark-val.is-neg{color:var(--ui-red,#ef4444)}
/* Titlebar buttons size descendant SVGs as icons; this SVG is a 34px-wide chart. */
.hermes-tp-tool .hermes-tp-spark{width:34px!important;height:14px!important}
.hermes-tp-chiptext{white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-tp-chipsep{color:var(--ui-text-quaternary,currentColor);opacity:.6;flex-shrink:0}
.hermes-tp-tool{padding:0!important}
.hermes-tp-tbchip{display:inline-flex;align-items:center;justify-content:flex-end;gap:5px;width:100%;height:100%;padding:0 6px;font-size:11px;color:var(--ui-text-tertiary);overflow:hidden}
.hermes-tp-tbchip .hermes-tp-chiptext{overflow:hidden;text-overflow:ellipsis;flex-shrink:0}
.hermes-tp-tool:hover .hermes-tp-tbchip{color:var(--foreground)}
.hermes-tp{display:flex;flex-direction:column;gap:6px;padding:6px 4px;font-size:12px;color:var(--ui-text-primary,inherit)}
.hermes-tp-top{display:flex;align-items:center;gap:8px}
.hermes-tp-top h2{font-size:13px;font-weight:600;margin:0}
.hermes-tp-ctl{margin-left:auto;display:flex;gap:8px}
.hermes-tp-seg{display:inline-flex;border:1px solid var(--ui-stroke-secondary);border-radius:5px;overflow:hidden}
.hermes-tp-seg button{padding:1px 7px;font:inherit;font-size:11px;background:transparent;border:0;color:var(--ui-text-secondary);cursor:pointer}
.hermes-tp-seg button:hover{background:var(--chrome-action-hover)}
.hermes-tp-seg button.is-on{background:var(--ui-stroke-secondary);color:var(--ui-text-primary,inherit)}
.hermes-tp-legend{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;font-size:11px}
.hermes-tp-legend button{display:inline-flex;align-items:center;gap:4px;padding:0;border:0;background:transparent;font:inherit;color:var(--ui-text-secondary);cursor:pointer}
.hermes-tp-legend button:hover,.hermes-tp-legend button.is-solo{color:var(--ui-text-primary,inherit)}
.hermes-tp-legend button.is-off{opacity:.35}
.hermes-tp-hint{margin-left:auto;color:var(--ui-text-tertiary)}
.hermes-tp-sw{display:inline-block;width:8px;height:8px;border-radius:2px;flex-shrink:0}
.hermes-tp-chart{margin-top:8px}
.hermes-tp-chead{display:flex;align-items:baseline;gap:14px}
.hermes-tp-chead h3{font-size:12.5px;font-weight:600;margin:0;min-width:64px}
.hermes-tp-now{display:inline-flex;align-items:baseline;gap:4px}
.hermes-tp-big{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.hermes-tp-big.is-down{color:var(--ui-text-secondary)}
.hermes-tp-pending{padding:24px 0;text-align:center}
.hermes-tp-lbl,.hermes-tp-foot,.hermes-tp-note{font-size:11px;color:var(--ui-text-tertiary)}
.hermes-tp-info{margin-left:auto;position:relative;box-sizing:border-box;width:13px;height:13px;border:1px solid var(--ui-text-tertiary);border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font:italic 600 9px/1 Georgia,serif;color:var(--ui-text-secondary);cursor:help;align-self:center}
.hermes-tp-info:hover::after,.hermes-tp-info:focus-visible::after{content:attr(data-tip);position:absolute;right:-2px;top:calc(100% + 5px);z-index:5;padding:4px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font:normal 400 11px/1.4 system-ui,sans-serif;white-space:normal;width:max-content;max-width:min(360px,calc(100vw - 32px));box-shadow:0 2px 8px rgba(0,0,0,.35);pointer-events:none}
.hermes-tp-info:hover,.hermes-tp-info:focus-visible{border-color:var(--ui-text-secondary);color:inherit;outline:none}
.hermes-tp-plot{position:relative;margin-top:2px}
.hermes-tp-plot svg{display:block;width:100%}
.hermes-tp-axis{fill:var(--ui-text-tertiary);font-size:10px}
.hermes-tp-ticks{display:flex;justify-content:space-between;font-size:10px;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;margin-top:-12px;pointer-events:none}
.hermes-tp-tip{position:absolute;z-index:4;pointer-events:none;min-width:150px;max-width:240px;padding:6px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);font-size:11.5px;line-height:1.45;box-shadow:0 2px 8px rgba(0,0,0,.35)}
.hermes-tp-tiptime{color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hermes-tp-tiphead{font-weight:600}
.hermes-tp-tiphead.is-down{margin-top:4px}
.hermes-tp-tiprow{display:flex;align-items:center;gap:5px}
.hermes-tp-tiprow.is-missing{color:var(--ui-text-tertiary);align-items:flex-start}
.hermes-tp-num{margin-left:auto;padding-left:12px;font-variant-numeric:tabular-nums}
.hermes-tp-capl{fill:#ef4444}
.hermes-tp-trow{display:flex;align-items:center;gap:8px}
.hermes-tp-ttext{font-variant-numeric:tabular-nums}
.hermes-tp-tiles-wrap{display:flex;flex-direction:column;gap:12px;margin:4px 0 14px}
.hermes-tp-tiles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.hermes-tp-tile{background:var(--ui-surface-secondary,rgba(127,127,127,.08));border-radius:10px;padding:12px 14px;min-width:0}
.hermes-tp-tiles-wrap[data-state=at] [data-tile=limit]{box-shadow:inset 0 0 0 1px var(--ui-orange,#d9822b)}
.hermes-tp-tiles-wrap[data-state=holding] [data-tile=limit]{box-shadow:inset 0 0 0 1px var(--ui-red,#dc3545)}
.hermes-tp-tlabel{font-size:11px;color:var(--ui-text-secondary)}
.hermes-tp-tbig{font-size:24px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums;line-height:1.15}
.hermes-tp-tiles-wrap[data-state=at] [data-tile=limit] .hermes-tp-tbig{color:var(--ui-orange,#d9822b)}
.hermes-tp-tof{font-size:14px;font-weight:500;color:var(--ui-text-secondary)}
.hermes-tp-tnote{font-size:11px;color:var(--ui-text-secondary)}
.hermes-tp-ctlrow{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.hermes-tp-limitctl{display:flex;align-items:center;gap:8px}
.hermes-tp-limit{display:inline-flex;align-items:center;gap:5px}
.hermes-tp-limit input{width:64px;font:inherit;font-size:12px;padding:3px 6px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:transparent;color:inherit}
.hermes-tp-limit input[aria-invalid=true]{border-color:var(--ui-red,#dc3545)}
.hermes-tp-burst{display:flex;flex-direction:column;align-items:flex-end;gap:4px;margin-left:auto}
.hermes-tp-brow{display:flex;align-items:center;gap:6px;white-space:nowrap}
.hermes-tp-btn.is-quiet{border-color:transparent}
.hermes-tp-wline{font-size:11px}
.hermes-tp-accts{display:flex;flex-direction:column;gap:7px}
.hermes-tp-acct{display:grid;grid-template-columns:56px minmax(0,1fr) 108px;align-items:center;gap:12px;font-size:12px}
.hermes-tp-aname{font-weight:600}
.hermes-tp-blocks{display:flex;gap:3px}
.hermes-tp-blocks>span{flex:1;height:9px;border-radius:2px;background:var(--ui-stroke-secondary,#2f3440)}
.hermes-tp-blocks>span.is-on{background:var(--ui-blue,#7aa2ff)}
.hermes-tp-acct.is-tight .hermes-tp-blocks>span.is-on,.hermes-tp-acct.is-paced .hermes-tp-blocks>span.is-on{background:var(--ui-orange,#d9822b)}
.hermes-tp-aleft{text-align:right;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-acct.is-tight .hermes-tp-aleft,.hermes-tp-acct.is-paced .hermes-tp-aleft{color:var(--ui-orange,#d9822b)}
.hermes-tp-acct.is-used .hermes-tp-aleft,.hermes-tp-acct.is-held .hermes-tp-aleft{color:var(--ui-red,#dc3545)}
.hermes-tp-budget>summary{display:flex;align-items:center;gap:8px;cursor:pointer;list-style:none}
.hermes-tp-budget>summary::before{content:'▸';font-size:10px;color:var(--ui-text-tertiary)}
.hermes-tp-budget[open]>summary::before{content:'▾'}
.hermes-tp-budget>summary h3{margin:0}
.hermes-tp-runway{color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-budget{margin-top:10px;display:flex;flex-direction:column;gap:4px}
.hermes-tp-bchart{margin-top:4px}
.hermes-tp-blegend{margin-left:auto;display:flex;flex-wrap:wrap;gap:2px 10px;font-size:10.5px;color:var(--ui-text-tertiary)}
.hermes-tp-bkey{display:inline-flex;align-items:center;gap:4px}
.hermes-tp-solid,.hermes-tp-dash{display:inline-block;width:12px;height:0;border-top:2px solid}
.hermes-tp-dash{border-top-style:dashed}
.hermes-tp-tick{display:inline-block;width:0;height:8px;border-left:2px solid}
.hermes-tp-burst{display:flex;flex-direction:column;gap:2px;font-size:11px}
.hermes-tp-btn{padding:1px 8px;font:inherit;font-size:11px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:transparent;color:var(--ui-text-primary,inherit);cursor:pointer}
.hermes-tp-btn:hover:not(:disabled){background:var(--chrome-action-hover)}
.hermes-tp-btn:disabled{opacity:.5;cursor:default}
.hermes-tp-warn{color:var(--ui-orange,#c2410c)}
.hermes-tp-vchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-vchart .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-vsplit{font-size:11px;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-tp-veff{font-size:10.5px;font-variant-numeric:tabular-nums;padding:1px 6px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-veff.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-veff.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-ovbadge{font-size:10.5px;font-variant-numeric:tabular-nums;padding:1px 6px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-ovbadge.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.14)}
.hermes-tp-tipov{color:var(--ui-orange,#f59e0b)}
.hermes-tp-chip-valmtok{white-space:nowrap;font-variant-numeric:tabular-nums;font-weight:500}
.hermes-tp-chip-valmtok.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-chip-valmtok.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-chip-meta{white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary)}
.hermes-tp-chip-meta.is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-cg{display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.08));border:1px solid var(--ui-stroke-secondary,#2a2f39);margin:2px 0 8px}
.hermes-tp-cg.is-pos{border-color:rgba(61,220,151,.35)}
.hermes-tp-cg.is-warn{border-color:rgba(245,158,11,.4)}
.hermes-tp-cg.is-neg{border-color:rgba(239,68,68,.45)}
.hermes-tp-cg-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hermes-tp-cg-title{font-size:11px;font-weight:600;color:var(--ui-text-secondary)}
.hermes-tp-cg-target{font-size:12.5px;font-weight:600;font-variant-numeric:tabular-nums}
.hermes-tp-cg-pills{margin-left:auto;display:inline-flex;align-items:center;gap:5px}
.hermes-tp-cg-pill{font-size:10px;font-weight:600;padding:1px 6px;border-radius:999px;background:var(--ui-surface-secondary,rgba(127,127,127,.14));color:var(--ui-text-secondary)}
.hermes-tp-cg-pill.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.14)}
.hermes-tp-cg-pill.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.15)}
.hermes-tp-cg-pill.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.15)}
.hermes-tp-cg-signals{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-cg-signals .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-cg-signals .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-cg-signals .is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-cg-reason{font-size:10.5px;color:var(--ui-text-tertiary);line-height:1.35}
.hermes-tp-vmode{margin-left:auto}
.hermes-tp-vtip{max-width:300px}
.hermes-tp-vticks{margin-top:4px;display:flex;flex-direction:column;gap:3px;border-top:1px solid var(--ui-stroke-secondary,#2a2f39);padding-top:4px}
.hermes-tp-vtickrow{display:flex;flex-wrap:wrap;align-items:baseline;gap:5px;font-size:11px}
.hermes-tp-vtitle{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:210px}
.hermes-tp-vwhy{width:100%;font-size:10px;color:var(--ui-text-tertiary);line-height:1.3}
.hermes-tp-vfoot{font-size:10.5px;color:var(--ui-text-tertiary);margin-top:2px;font-variant-numeric:tabular-nums}
.hermes-tp-vover{margin-top:6px;padding:6px 8px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:6px;background:var(--ui-surface-secondary,rgba(127,127,127,.08));display:flex;flex-direction:column;gap:5px}
.hermes-tp-vover-head{font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-vover-row{display:flex;align-items:center;gap:6px}
.hermes-tp-vscore{width:54px;font:inherit;font-size:11.5px;padding:2px 5px;border:1px solid var(--ui-stroke-secondary);border-radius:4px;background:transparent;color:inherit}
.hermes-tp-vreason{flex:1;min-width:0;font:inherit;font-size:11.5px;padding:2px 6px;border:1px solid var(--ui-stroke-secondary);border-radius:4px;background:transparent;color:inherit}
.hermes-tp-svwrap{display:inline-flex;align-items:center}
.hermes-tp-svpill{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;border:1px solid var(--ui-stroke-secondary,#3b4252);background:var(--ui-surface-secondary,rgba(127,127,127,.10));font:inherit;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary,#b5bcc9);cursor:pointer;white-space:nowrap}
.hermes-tp-svpill:hover{background:var(--chrome-action-hover);color:var(--ui-text-primary,inherit)}
.hermes-tp-svpill.is-pos{color:var(--ui-green,#3ddc97);border-color:rgba(61,220,151,.35)}
.hermes-tp-svpill.is-neg{color:var(--ui-red,#ef4444);border-color:rgba(239,68,68,.4)}
.hermes-tp-svpill.is-est{color:var(--ui-blue,#7aa2ff);border-color:rgba(122,162,255,.35)}
.hermes-tp-svpop{display:flex;flex-direction:column;gap:7px;padding:10px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:8px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font-size:12px;box-shadow:0 4px 16px rgba(0,0,0,.35);z-index:50}
.hermes-tp-svhead{display:flex;align-items:center;gap:6px}
.hermes-tp-svhead strong{font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-svtag{margin-left:auto;font-size:10px;padding:1px 5px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-svwhy{font-size:11px;color:var(--ui-text-secondary);line-height:1.35}
.hermes-tp-svtargets{display:flex;flex-wrap:wrap;gap:4px;max-height:196px;overflow-y:auto;overscroll-behavior:contain;padding-right:2px}
.hermes-tp-svtargets.is-list{flex-direction:column;flex-wrap:nowrap;gap:3px}
.hermes-tp-svtarget-bar{display:flex;align-items:center;gap:4px;width:100%}
.hermes-tp-svmeta-toggle{margin-left:auto}
.hermes-tp-svtargets button,.hermes-tp-svquick button{padding:1px 6px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:4px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:10.5px;cursor:pointer}
.hermes-tp-svtargets button.is-on,.hermes-tp-svquick button.is-on{background:var(--ui-stroke-secondary,#2a2f39);color:var(--ui-text-primary,inherit);font-weight:600}
.hermes-tp-svtargets.is-list .hermes-tp-svcard{display:flex;align-items:center;gap:6px;width:100%;text-align:left;padding:3px 6px}
.hermes-tp-svcid{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:10px;color:var(--ui-text-tertiary);flex-shrink:0}
.hermes-tp-svctitle{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-svcbadge{margin-left:auto;flex-shrink:0;font-variant-numeric:tabular-nums;font-weight:600}
.hermes-tp-svcbadge.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-svcbadge.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-svcbadge.is-est{color:var(--ui-blue,#7aa2ff);font-weight:500}
.hermes-tp-svcbadge.is-muted{color:var(--ui-text-tertiary);font-weight:400}
.hermes-tp-svquick{display:grid;grid-template-columns:repeat(11,minmax(0,1fr));gap:2px}
.hermes-tp-svquick button{padding:2px 0;text-align:center;font-variant-numeric:tabular-nums}
.hermes-tp-svevs{display:flex;flex-direction:column;gap:2px;border-top:1px solid var(--ui-stroke-secondary,#2a2f39);padding-top:5px;font-size:10.5px;color:var(--ui-text-tertiary)}
.hermes-tp-svev{display:flex;gap:6px;align-items:baseline}
.hermes-tp-svev .is-pos{color:var(--ui-green,#3ddc97);font-variant-numeric:tabular-nums}
.hermes-tp-svev .is-neg{color:var(--ui-red,#ef4444);font-variant-numeric:tabular-nums}
.hermes-tp-titlewrap{display:flex;align-items:baseline;gap:10px;min-width:0}
.hermes-tp-grafinline>div{margin-top:0!important;font-size:10.5px!important}
.hermes-tp-tabs{display:flex;align-items:center;gap:2px;border-bottom:1px solid var(--ui-stroke-secondary,#2a2f39);margin:2px 0 4px;padding-bottom:1px}
.hermes-tp-tab{display:inline-flex;align-items:center;gap:5px;padding:5px 10px;margin-bottom:-2px;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:11.5px;font-weight:500;cursor:pointer;transition:color .12s ease,border-color .12s ease}
.hermes-tp-tab:hover{color:var(--ui-text-primary,inherit)}
.hermes-tp-tab.is-on{color:var(--ui-text-primary,inherit);border-bottom-color:var(--ui-blue,#7aa2ff);font-weight:600}
.hermes-tp-tabbadge{font-size:9.5px;font-weight:600;padding:1px 5px;border-radius:999px;background:var(--ui-surface-secondary,rgba(127,127,127,.14));color:var(--ui-text-secondary)}
.hermes-tp-tabbadge.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.14)}
.hermes-tp-tabbadge.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.15)}
.hermes-tp-tabbadge.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.15)}
.hermes-tp-scorecard{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:2px 0 4px}
@media (max-width:560px){.hermes-tp-scorecard{grid-template-columns:repeat(2,minmax(0,1fr))}}
.hermes-tp-kpi{display:flex;flex-direction:column;gap:2px;padding:9px 10px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.07));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.07));min-width:0}
.hermes-tp-kpi-top{display:flex;align-items:center;justify-content:space-between;gap:4px}
.hermes-tp-kpi-lbl{font-size:10.5px;font-weight:500;color:var(--ui-text-tertiary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-val{font-size:18px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.2;letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-val.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-kpi-val.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-kpi-unit{font-size:11px;font-weight:400;color:var(--ui-text-tertiary)}
.hermes-tp-kpi-sub{font-size:10.5px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-sub.is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-kpi-split{font-size:10px;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary);white-space:nowrap}
.hermes-tp-kpi-split .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-kpi-split .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-trend{font-size:9.5px;font-weight:600;padding:1px 5px;border-radius:4px;font-variant-numeric:tabular-nums;white-space:nowrap}
.hermes-tp-trend.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.12)}
.hermes-tp-trend.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.12)}
.hermes-tp-trend.is-neutral{color:var(--ui-text-tertiary);background:var(--ui-surface-secondary,rgba(127,127,127,.1))}
.hermes-tp-card{padding:8px 10px 6px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.045));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.06));margin-top:4px}
.hermes-tp-chead-right{margin-left:auto;display:inline-flex;align-items:center;gap:6px}
.hermes-tp-grid{stroke:var(--ui-stroke-secondary,#2a2f39);stroke-opacity:.42;stroke-dasharray:2 3;stroke-width:.75;vector-effect:non-scaling-stroke}
.hermes-tp-effchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-effchart .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-axis-amber{fill:var(--ui-orange,#f59e0b);opacity:.85}
.hermes-tp-pillbtn{display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:10.5px;cursor:pointer}
.hermes-tp-pillbtn.is-on{background:var(--ui-stroke-secondary);color:var(--ui-text-primary,inherit)}
.hermes-tp-dot{display:inline-block;width:6px;height:6px;border-radius:50%}
.hermes-tp-sublegend{margin-top:4px;padding-top:4px;border-top:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.06))}
.hermes-tp-tiles.is-two{grid-template-columns:repeat(2,minmax(0,1fr))}
.hermes-tp-breakdowns,.hermes-tp-controls-tab{display:flex;flex-direction:column;gap:6px}
.hermes-tp-table-wrap{overflow-x:auto;margin-top:4px}
.hermes-tp-table{width:100%;border-collapse:collapse;font-size:11.5px;font-variant-numeric:tabular-nums}
.hermes-tp-table th{text-align:left;font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.03em;color:var(--ui-text-tertiary);padding:4px 6px;border-bottom:1px solid var(--ui-stroke-secondary,#2a2f39)}
.hermes-tp-table td{padding:5px 6px;border-bottom:1px solid rgba(127,127,127,.1);vertical-align:middle}
.hermes-tp-table tbody tr{cursor:pointer;transition:background .1s ease}
.hermes-tp-table tbody tr:hover{background:var(--chrome-action-hover,rgba(255,255,255,.04))}
.hermes-tp-table tbody tr.is-solo{background:rgba(122,162,255,.12)}
.hermes-tp-table tbody tr.is-off{opacity:.38}
.hermes-tp-table .is-num{text-align:right;white-space:nowrap}
.hermes-tp-table .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-table .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-table .is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-gwcell{display:inline-flex;align-items:center;gap:6px;font-weight:500}
.hermes-tp-barcell{display:inline-flex;align-items:center;justify-content:flex-end;gap:6px;min-width:92px}
.hermes-tp-bar{display:inline-block;height:6px;max-width:56px;border-radius:2px;opacity:.75}
.hermes-tp-evlist{display:flex;flex-direction:column;gap:2px;margin-top:4px}
.hermes-tp-evrow{display:grid;grid-template-columns:42px minmax(0,1fr) auto;align-items:baseline;gap:8px;padding:4px 6px;border-radius:5px;cursor:pointer;font-size:11.5px}
.hermes-tp-evrow:hover,.hermes-tp-evrow.is-selected{background:var(--chrome-action-hover,rgba(255,255,255,.05))}
.hermes-tp-evdelta{font-weight:600;font-variant-numeric:tabular-nums;text-align:right}
.hermes-tp-evdelta.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-evdelta.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-evmain{min-width:0}
.hermes-tp-evtitle{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-evwhy{font-size:10px;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-evmeta{font-size:10px;color:var(--ui-text-tertiary);white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-tp-swchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-swkpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin:5px 0 4px}
@media (max-width:560px){.hermes-tp-swkpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
.hermes-tp-swkpi{display:flex;flex-direction:column;gap:1px;padding:5px 7px;border-radius:6px;background:var(--ui-surface-secondary,rgba(127,127,127,.06));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.05));min-width:0}
.hermes-tp-swkpi-val{font-size:13.5px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-swkpi-val.is-pos{color:var(--ui-green,#3ddc97)}
`

// Additive plugin-owned area protocol, shared with lanes; no dependency on it.
export function stripArea() {
  const key = Symbol.for('hermes.lanes.stripRight.v1')
  return globalThis[key] ||= { hosts: new Set(), item: null, listeners: new Set(),
    notify() { for (const fn of [...this.listeners]) fn() } }
}

// The lease is released only after the old placement has committed its unmount.
// Two independently committed roots must never each run Throughput's subscriptions.
export function ExclusiveChip({ ctx, component = Throughput }) {
  const area = stripArea(), token = useRef({}).current
  const [owned, setOwned] = useState(false)
  useEffect(() => {
    const acquire = () => {
      if (!area.lease) { area.lease = token; setOwned(true) }
    }
    area.listeners.add(acquire); acquire()
    return () => {
      area.listeners.delete(acquire)
      if (area.lease === token) { area.lease = null; area.notify() }
    }
  }, [area, token])
  return owned ? h(component, { ctx }) : null
}

export function ChipPlacement({ ctx, component }) {
  const area = stripArea()
  const [, update] = useState(0)
  useEffect(() => {
    const changed = () => update((n) => n + 1)
    area.listeners.add(changed)
    return () => area.listeners.delete(changed)
  }, [area])
  return area.hosts.size ? null : h(ExclusiveChip, { ctx, component })
}

export function registerStripChip(ctx, component = Throughput) {
  const area = stripArea()
  const item = { render: () => h(ExclusiveChip, { ctx, component }) }
  area.item = item; area.notify()
  return () => { if (area.item === item) { area.item = null; area.notify() } }
}

// Titlebar placement: hosts the chip (so the status-bar fallback and the lanes strip stand down) and takes the
// single-subscription lease like any other placement.
export function TitlebarHost({ ctx, component = Throughput }) {
  const area = stripArea(), token = useRef({}).current
  useEffect(() => {
    area.hosts.add(token); area.notify()
    return () => { area.hosts.delete(token); area.notify() }
  }, [area, token])
  return h(ExclusiveChip, { ctx, component: component === Throughput ? TitlebarThroughput : component })
}
const TitlebarThroughput = ({ ctx }) => h(Throughput, { ctx, placement: 'titlebar' })

export function titlebarTool(ctx, component) {
  return {
    id: 'throughput',
    label: 'Throughput',
    title: 'Throughput: tokens and cards done (rate now). Click for the panel; right-click: limit and raise',
    span: TITLEBAR_SPAN,
    className: 'hermes-tp-tool',
    icon: h(TitlebarHost, { ctx, component }),
    // The span trigger handles its descendants. The outer button handles keyboard and its own padding.
    onSelect: (event) => {
      if (!event || event.detail === 0 || (event.currentTarget && event.target === event.currentTarget)) window.dispatchEvent(new window.Event(TOGGLE_EVENT))
    }
  }
}

export default {
  id: 'throughput',
  name: 'Throughput',
  description: 'Titlebar chip + panel: tokens, sessions and cards per gateway over time.',
  register(ctx) {
    grafanaOs = ctx.os
    const style = document.createElement('style')
    style.textContent = CSS + `.hermes-tp-tool{width:max-content!important;min-width:calc(${TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:min(540px,52vw)!important}`
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    // Titlebar, left of the llm-split chip; the status bar keeps a fallback for when no titlebar host is mounted.
    ctx.register({ id: 'titlebar-chip', area: 'titleBar.tools.right', order: 40, data: titlebarTool(ctx) })
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 7, render: () => h(ChipPlacement, { ctx }) })
    if (sdk.COMPOSER_AREAS?.underside) {
      ctx.register({ id: 'session-value', area: sdk.COMPOSER_AREAS.underside, order: 20, render: () => h(SessionValuePill, { ctx }) })
    }
    ctx.register({
      id: 'show-throughput',
      area: PALETTE_AREA,
      data: {
        id: 'show-throughput', label: 'Show throughput', keywords: ['throughput', 'tokens', 'cards', 'sessions', 'rate'],
        run: () => window.dispatchEvent(new window.Event('hermes-show-throughput'))
      }
    })
  }
}
