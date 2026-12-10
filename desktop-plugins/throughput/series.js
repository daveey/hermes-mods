// Series math, view persistence and chip rate/efficiency summaries.
import { DEFAULT_VIEW, FIXED, GROUPS, PALETTE, RANGES, STORE_KEY, UNITS, UNIT_S } from './constants.js'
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
export function sampledSeconds(payload, metric, gw, cache = false) {
  const s = payload?.sampled || {}
  const a = metric === 'tokens'
    ? (cache && s.tokens?.[gw] ? s.tokens[gw] : (s.tokens_io?.[gw] ?? s.tokens_cache?.[gw]))
    : s[metric]?.[gw]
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
// Pool counters have provider/model labels, not caller gateways. A gateway subset cannot inherit fleet spend.
export function tokenGroups(payload, gws) {
  if (payload?.token_scope !== 'fleet' || payload?.by === 'model') return gws
  const groups = payload.token_groups || []
  return payload.gateways?.every((g) => gws.includes(g)) || (gws.length > 0 && gws.every((g) => groups.includes(g))) ? groups : []
}
export function rateNow(payload, metric, gws, view) {
  if (metric === 'tokens') gws = tokenGroups(payload, gws)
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
  if (metric === 'tokens') gws = tokenGroups(payload, gws)
  const L = []
  // Model layers are contributions to fleet throughput. Their per-model sample
  // durations remain available for breakdowns but cannot be added as rates.
  const stackMinutes = metric === 'tokens' && payload?.token_scope === 'fleet' && payload?.by === 'model'
    ? payload.sampled?.token_stack?.[view.cache ? 'tokens' : 'tokens_io'] : null
  const stackSeconds = Array.isArray(stackMinutes) ? stackMinutes.map(n => n * 60) : null
  for (const g of gws) {
    const c = counts(payload, metric, g, view.cache)
    if (c) L.push({ g, v: toRate(c, stackSeconds ?? sampledSeconds(payload, metric, g, view.cache) ?? payload.bucket_s, view.unit) })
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
  if (metric === 'tokens') gws = tokenGroups(payload, gws)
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
  if (payload?.token_scope === 'fleet') return [] // missing pool telemetry is null, not missing gateway reporters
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
  // Legacy summaries use a gateway/session denominator, never the canonical fleet pool.
  const valPerMtok = payload.token_scope === 'fleet' ? null : (typeof vs?.val_per_mtok === 'number' ? vs.val_per_mtok : (typeof ps?.val_per_mtok === 'number' ? ps.val_per_mtok : null))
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

export { finiteMetric }