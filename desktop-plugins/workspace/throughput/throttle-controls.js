// Budget forecasts, burst/limit controls and subscription tiles.
import { createElement as h, useState } from 'react'
import { Seg, W } from './charts.js'
import { fmt, timeLabel } from './series.js'
import { BUDGET_COLORS, BURST_FACTORS, BURST_HOURS, accountRow, budgetOffered, burstText, chartSeries, fmtFactor, fmtHours, limitChoice, pacingIsOff, parseLimitK, poolName, projectionText, scopeText, scopeTitle, tiles } from './throttle-model.js'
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