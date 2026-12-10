import { createElement as h } from 'react'
import { fmt, chipNumbers } from './series.js'

// IO only, from the CP-backed series. Missing observations remain unknown.
export function burnTokenRates(payload) {
  const n = chipNumbers(payload, { range: '1h', unit: 'm', cache: false })
  return { total: n?.tok ?? null, partial: Boolean(n?.tokUnknown?.length) }
}

export function freshSpend(payload, now = Date.now()) {
  const age = now - Date.parse(payload?.at)
  return Number.isFinite(age) && age >= 0 && age <= 90000 ? payload : null
}

export function BurnRateStrip({ spend, tokens = null }) {
  const rows = [{ ...spend?.total, lane: 'total' }, ...(spend?.lanes || [])]
  return h('div', { 'data-burn-strip': '', style: { display: 'flex', flexWrap: 'wrap', gap: '4px 12px', padding: '6px 10px', fontSize: 11 } },
    ...rows.map((row) => {
      const dollar = row.coverage === 'complete' && Number.isFinite(row.usd_per_hour) && row.usd_per_hour >= 0 ? `$${row.usd_per_hour.toFixed(2)}/hr` : '$/hr unknown'
      const rate = row.lane === 'total' ? tokens?.total : spend?.lane_token_estimates?.[row.lane]
      const prefix = row.lane === 'total' ? (tokens?.partial ? '≥' : '') : '~'
      const model = row.top_model || 'unknown'
      return h('span', { key: row.lane, 'data-burn-lane': row.lane, title: 'Tokens: CP observed fleet minutes; ~ lane estimates (coverage unknown). Spend: attributed 5-minute window; unknown is not zero.' },
        `${row.lane}: ${Number.isFinite(rate) && rate >= 0 ? prefix + fmt(rate) : '–'} tok/min · ${dollar} · `,
        row.top_card ? `${row.top_card} / ` : '',
        h('span', { 'data-burn-model': model, style: model === 'unknown' || row.unknown_model ? { color: 'var(--color-red-500, #ef4444)' } : undefined }, model))
    }))
}
