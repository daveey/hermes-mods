// Shared chart primitives, stacked throughput and efficiency charts.
import { createElement as h, useState } from 'react'
import { fmt, fmtSigned, layers, notReporting, rateNow, timeLabel, tokenGroups } from './series.js'
import { NOREP, VALUE_AMBER, VALUE_GREEN, VALUE_RED } from './constants.js'
import { THROTTLE_RED } from './throttle-model.js'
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
  if (up === 'tokens' && payload?.token_scope === 'fleet' && payload?.by !== 'model') {
    gws = tokenGroups(payload, gws)
    colors = { ...colors, pool: '#7aa2ff' }
    title = 'Fleet pool tokens'
  }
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
  const peak = (t) => t.some((v) => v != null) ? fmt(Math.max(...t.map((v) => v || 0), 0)) : fmt(null)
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
    up === 'tokens' && payload?.token_scope === 'fleet' && payload?.by !== 'model'
      ? h('div', { className: 'hermes-tp-note', role: 'note' },
          'Pool spend is fleet-wide; scraper hosts do not identify caller gateways.' +
          (!gws.length ? ' Select All gateways to view fleet spend; no data means unknown, not zero.' : ''))
      : null,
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

export { Chart, Seg, Spark, W }