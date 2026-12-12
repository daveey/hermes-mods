// Value flow chart and on-demand calibration queue.
import { useState, useRef, useEffect, createElement as h } from 'react'
import { fmt, fmtSigned, timeLabel, toRate, valueRateInUnit } from './series.js'
import { validValue } from './snapshots.js'
import { Seg, W } from './charts.js'
import { VALUE_AMBER, VALUE_GREEN, VALUE_RED } from './constants.js'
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