// Historic efficiency, window scorecards and gateway/model breakdowns.
import { counts, finiteMetric, layers, sampledSeconds, tokenGroups, toRate, valueRateInUnit } from './series.js'
import { validValue } from './snapshots.js'
import { UNIT_S } from './constants.js'
import { accountRow, fmtFactor, limitChoice, tiles } from './throttle-model.js'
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

  for (const g of tokenGroups(payload, gws)) {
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
  }
  for (const g of gws) {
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
  const observedTokRates = eff.tokRateTotal.filter((v) => v != null && Number.isFinite(v))
  const peakTokRate = observedTokRates.length ? Math.max(...observedTokRates) : null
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

  // Missing canonical pool telemetry must not resurrect the legacy gateway denominator.
  const valPerMtok = eff.hasValue && hasTokIo && totalTokIo > 0
    ? totalValNet / (totalTokIo / 1e6)
    : null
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
    const tokens = Array.isArray(arr) && arr.some((v) => v != null) ? arr.reduce((a, b) => a + (b || 0), 0) : null
    const sec = sampledSeconds(modelPayload, 'tokens', model, view.cache) ?? bs
    const rates = Array.isArray(arr) ? toRate(arr, sec, view.unit) : []
    const validRates = rates.filter((v) => v != null)
    const avgRate = validRates.length ? validRates.reduce((a, b) => a + b, 0) / validRates.length : null
    const peakRate = validRates.length ? Math.max(...validRates) : null
    return { model, tokens, avgRate, peakRate }
  })
  const total = rows.reduce((a, r) => a + r.tokens, 0)
  for (const r of rows) r.sharePct = r.tokens == null ? null : total > 0 ? (100 * r.tokens) / total : 0
  return rows.sort((a, b) => (b.tokens ?? -1) - (a.tokens ?? -1) || a.model.localeCompare(b.model))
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