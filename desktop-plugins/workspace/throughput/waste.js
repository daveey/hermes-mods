// Direct token attrition strip (sourced from plugins/health snapshot, separate from CP whole-run share).
import { createElement as h } from 'react'
import { REQUEST_TIMEOUT_MS } from './constants.js'
import { resolveFleetConnectionId } from './fleet.js'
import { fmt } from './series.js'

const WINDOW_FOR_RANGE = { '1h': '1h', '6h': '24h', '24h': '24h', '7d': '7d' }
const MECE_GROUPS = [
  ['waste', 'Waste'],
  ['in_flight', 'Open Backlog'],
  ['interactive', 'Interactive'],
  ['shipped', 'Shipped']
]

export function attritionWindowForRange(range) {
  return WINDOW_FOR_RANGE[range] || '24h'
}

export function validAttrition(attrition) {
  return Boolean(attrition && typeof attrition === 'object' && typeof attrition.available === 'boolean')
}

export function hasAttritionMetrics(attrition) {
  return (
    validAttrition(attrition) &&
    attrition.available === true &&
    Number(attrition.gross_tokens) > 0 &&
    Number.isFinite(attrition.direct_waste_pct)
  )
}

export function wasteTone(attrition) {
  if (!hasAttritionMetrics(attrition)) return null
  const pct = Number(attrition.direct_waste_pct)
  if (pct >= 45) return 'neg'
  if (pct >= 25) return 'warn'
  return 'pos'
}

export async function fetchHealthAttrition(ctx, win) {
  const api = typeof globalThis.window?.hermesDesktop?.api === 'function' ? globalThis.window.hermesDesktop.api : ctx?.api
  if (typeof api !== 'function') return null
  try {
    const connId = await resolveFleetConnectionId()
    const path = `/api/plugins/health/snapshot?window=${encodeURIComponent(win)}`
    const body = await api({ path, method: 'GET', timeoutMs: REQUEST_TIMEOUT_MS, ...(connId ? { connectionId: connId } : {}) })
    const a = body?.token_attrition
    if (!validAttrition(a) || a.window !== win) return null
    return a
  } catch {
    return null
  }
}

export function TokenWasteStrip({ attrition, range, expanded = false, onToggle }) {
  if (!validAttrition(attrition)) return null
  const win = attrition.window || attritionWindowForRange(range)
  const rangeNote = range === '6h' ? ' (24h window)' : ''
  const hasMetrics = hasAttritionMetrics(attrition)
  if (!hasMetrics) {
    const reason = attrition.available === false ? 'unavailable' : 'no token usage in window'
    return h('div', { className: 'hermes-tp-waste is-unavailable', 'data-slot': 'token-waste' },
      h('span', { className: 'hermes-tp-waste-lbl' }, `Direct Token Waste · ${win}${rangeNote}`),
      h('span', { className: 'hermes-tp-waste-muted' }, reason))
  }

  const gross = Number(attrition.gross_tokens)
  const waste = Number(attrition.direct_waste_tokens) || 0
  const wastePct = Number(attrition.direct_waste_pct)
  const tone = wasteTone(attrition)
  const cache = attrition.cache_miss_tax || null
  const elig = Number(cache?.eligible_input_tokens) || 0
  const hasTax = elig > 0 && Number.isFinite(cache?.pct)
  const hitPct = hasTax && Number.isFinite(cache?.cache_read_tokens) ? (100 * cache.cache_read_tokens) / elig : null

  const buckets = Array.isArray(attrition.buckets) ? attrition.buckets.filter((b) => b && typeof b === 'object') : []
  const groups = MECE_GROUPS.map(([kind, label]) => {
    const tokens = buckets.filter((b) => b.kind === kind).reduce((s, b) => s + (Number.isFinite(b.tokens) ? b.tokens : 0), 0)
    return { kind, label, tokens, pct: (100 * tokens) / gross }
  })
  const nonZeroBuckets = buckets
    .filter((b) => Number.isFinite(b.tokens) && b.tokens > 0)
    .sort((a, b) => b.tokens - a.tokens)

  return h('section', { className: 'hermes-tp-waste', 'data-slot': 'token-waste', 'aria-label': `Direct token waste (${win})` },
    h('button', {
      type: 'button',
      className: 'hermes-tp-waste-toggle',
      'aria-expanded': Boolean(expanded),
      title: 'Telemetry-bridge MECE direct token waste (distinct from CP whole-run share above)',
      onClick: onToggle
    },
      h('span', { className: 'hermes-tp-waste-lbl' }, `Direct Token Waste · ${win}${rangeNote}`),
      h('span', { className: 'hermes-tp-waste-stats' },
        `${fmt(gross)} tok · `,
        h('span', { className: `hermes-tp-waste-pct is-${tone}` }, `${wastePct.toFixed(1)}% wasted (${fmt(waste)})`),
        hasTax ? ` · Cache-miss tax ${cache.pct.toFixed(1)}%` : ''),
      h('span', { className: 'hermes-tp-waste-caret', 'aria-hidden': true }, expanded ? '▾' : '▸')),
    expanded ? h('div', { className: 'hermes-tp-waste-detail' },
      h('div', {
        className: 'hermes-tp-waste-bar',
        role: 'img',
        'aria-label': groups.map((g) => `${g.label}: ${g.pct.toFixed(1)}%`).join(' · ')
      }, groups.map((g) => h('span', {
        key: g.kind,
        'data-kind': g.kind,
        style: { width: `${Math.max(0, Math.min(100, g.pct))}%` },
        title: `${g.label}: ${fmt(g.tokens)} (${g.pct.toFixed(1)}%)`
      }))),
      h('div', { className: 'hermes-tp-waste-legend' },
        groups.map((g) => h('span', { key: g.kind, 'data-kind': g.kind }, `${g.label} ${g.pct.toFixed(1)}%`))),
      nonZeroBuckets.length ? h('table', { className: 'hermes-tp-table hermes-tp-waste-table' },
        h('thead', null, h('tr', null,
          h('th', { scope: 'col' }, 'Bucket'),
          h('th', { scope: 'col', className: 'is-num' }, 'Tokens'),
          h('th', { scope: 'col', className: 'is-num' }, '% Gross'))),
        h('tbody', null, nonZeroBuckets.map((b, i) => h('tr', { key: b.id || i },
          h('td', null, b.label || b.id),
          h('td', { className: 'is-num' }, fmt(b.tokens)),
          h('td', { className: 'is-num' }, `${((100 * b.tokens) / gross).toFixed(1)}%`))))) : null,
      hasTax ? h('div', { className: 'hermes-tp-waste-tax' },
        `Orthogonal Cache-Miss Tax: ${cache.pct.toFixed(1)}% (${fmt(cache.tokens)}) · ${hitPct != null ? `${hitPct.toFixed(1)}% cache hit` : '—'} (not added to direct waste)`) : null) : null)
}
