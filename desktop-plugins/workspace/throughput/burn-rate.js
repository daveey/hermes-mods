import { createElement as h } from 'react'
import { fmt } from './series.js'

// One CP run snapshot for both total and lanes; the chart is sampled IO.
export function burnTokenRates(payload) {
  return payload?.source === 'cp_run_usage' ? payload : { total: null, lanes: {} }
}

export function freshSpend(payload, now = Date.now()) {
  const age = now - Date.parse(payload?.at)
  return Number.isFinite(age) && age >= 0 && age <= 90000 ? payload : null
}

export function BurnRateStrip({ spend, tokens = null }) {
  const lanes = new Map((spend?.lanes || []).map(row => [row.lane, row]))
  for (const lane of Object.keys(tokens?.lanes || {})) if (!lanes.has(lane)) lanes.set(lane, { lane })
  const rows = [{ ...spend?.total, lane: 'total' }, ...lanes.values()]
  return h('div', { 'data-burn-strip': '', style: { display: 'flex', flexWrap: 'wrap', gap: '4px 12px', padding: '6px 10px', fontSize: 11 } },
    h('span', { 'data-burn-observed': '' }, `CP card-run observations · ${tokens?.window_seconds ? tokens.window_seconds / 60 + '-minute window' : 'window unknown'} · ${tokens?.freshness || 'freshness unknown'} · as of ${tokens?.at || 'unknown'} (input + output; separate from sampled IO chart)`),
    ...rows.map((row) => {
      const dollar = row.coverage === 'complete' && Number.isFinite(row.usd_per_hour) && row.usd_per_hour >= 0 ? `$${row.usd_per_hour.toFixed(2)}/hr` : '$/hr unknown'
      const rate = row.lane === 'total' ? tokens?.total : tokens?.lanes?.[row.lane]
      const coverage = row.lane === 'total' ? tokens?.coverage : tokens?.lane_coverage?.[row.lane]
      const prefix = coverage === 'partial' ? '≥' : ''
      const model = row.top_model || 'unknown'
      return h('span', { key: row.lane, 'data-burn-lane': row.lane, title: `Tokens: CP card-run adjacent cumulative observations; ${coverage || 'unknown'} coverage. ≥ is an observed lower bound, not a complete rate. Spend coverage is independent; unknown is not zero.` },
        `${row.lane}: ${Number.isFinite(rate) && rate >= 0 ? prefix + fmt(rate) : '–'} tok/min · ${dollar} · `,
        row.top_card ? `${row.top_card} / ` : '',
        h('span', { 'data-burn-model': model, style: model === 'unknown' || row.unknown_model ? { color: 'var(--color-red-500, #ef4444)' } : undefined }, model))
    }),
    Number.isFinite(tokens?.unattributed_tokens_per_min) && tokens.unattributed_tokens_per_min > 0 && h('span', { 'data-burn-unattributed': '' }, `Unattributed: ${fmt(tokens.unattributed_tokens_per_min)} tok/min`))
}
