import { createElement as h, useState } from 'react'
import { fmt } from './series.js'

// One CP run snapshot for both total and lanes; the chart is sampled IO.
export function burnTokenRates(payload) {
  return payload?.source === 'cp_run_usage' ? payload : { total: null, lanes: {} }
}

export function freshSpend(payload, now = Date.now()) {
  const age = now - Date.parse(payload?.at)
  return Number.isFinite(age) && age >= 0 && age <= 90000 ? payload : null
}

const validRate = value => Number.isFinite(value) && value >= 0
const spendRate = row => row?.coverage === 'complete' && validRate(row.usd_per_hour) ? row.usd_per_hour : null
const coverageNote = 'Tokens: CP card-run adjacent cumulative observations. ≥ is an observed lower bound, not a complete rate. Spend coverage is independent; unknown is not zero.'

// Deliberately mounted only in Breakdowns, never ahead of the panel header/tabs.
export function BurnRateTable({ spend, tokens = null }) {
  const [sort, setSort] = useState({ key: 'rate', descending: true })
  const lanes = new Map((spend?.lanes || []).map(row => [row.lane, row]))
  for (const lane of Object.keys(tokens?.lanes || {})) if (!lanes.has(lane)) lanes.set(lane, { lane })
  const rowData = (row, total = false) => ({
    ...row, lane: total ? 'total' : row.lane,
    rate: total ? tokens?.total : tokens?.lanes?.[row.lane],
    tokenCoverage: total ? tokens?.coverage : tokens?.lane_coverage?.[row.lane],
    usd: spendRate(row)
  })
  const rows = [...lanes.values()].map(row => rowData(row)).sort((a, b) => {
    const av = a[sort.key], bv = b[sort.key]
    // Unknown numeric values stay last in either direction.
    if (sort.key !== 'lane') {
      if (!validRate(av)) return !validRate(bv) ? a.lane.localeCompare(b.lane) : 1
      if (!validRate(bv)) return -1
    }
    const order = sort.key === 'lane' ? av.localeCompare(bv) : av - bv
    return (sort.descending ? -order : order) || a.lane.localeCompare(b.lane)
  })
  const heading = (key, label) => h('th', { key, scope: 'col', 'aria-sort': sort.key === key ? (sort.descending ? 'descending' : 'ascending') : 'none' },
    h('button', { type: 'button', className: 'hermes-tp-burn-sort', onClick: () => setSort({ key, descending: sort.key === key ? !sort.descending : key !== 'lane' }) }, label, sort.key === key ? (sort.descending ? ' ↓' : ' ↑') : ''))
  const renderRow = row => h('tr', { key: row.lane, 'data-burn-lane': row.lane, title: coverageNote },
    h('th', { scope: 'row' }, h('span', { className: 'hermes-tp-burn-truncate', title: row.lane }, row.lane)),
    h('td', { className: 'is-num', title: `Token coverage: ${row.tokenCoverage || 'unknown'}` }, validRate(row.rate) ? `${row.tokenCoverage === 'partial' ? '≥' : ''}${fmt(row.rate)}` : '–'),
    h('td', { className: 'is-num', title: `Spend coverage: ${row.coverage || 'unknown'}` }, row.usd == null ? '–' : `$${row.usd.toFixed(2)}`),
    h('td', null, h('span', { className: 'hermes-tp-burn-truncate', title: row.top_card || 'No card attribution' }, row.top_card || '–')),
    h('td', null, h('span', { className: 'hermes-tp-burn-truncate', 'data-burn-model': row.top_model || 'unknown', title: row.top_model || 'Model unknown' }, row.top_model || '–')))
  return h('section', { className: 'hermes-tp-card', 'data-table': 'burn-rates' },
    h('div', { className: 'hermes-tp-chead' }, h('h3', null, 'CP Burn Rate'), h('span', { className: 'hermes-tp-lbl' }, 'in+out only')),
    h('div', { className: 'hermes-tp-note', 'data-burn-observed': '', title: coverageNote },
      `CP card-run observations · ${tokens?.window_seconds ? tokens.window_seconds / 60 + '-minute window' : 'window unknown'} · ${tokens?.freshness || 'freshness unknown'} · as of ${tokens?.at || 'unknown'}. Separate from sampled IO chart; ≥ partial token coverage, – unavailable (not zero).`),
    h('div', { className: 'hermes-tp-table-wrap hermes-tp-burn-scroll' },
      h('table', { className: 'hermes-tp-table hermes-tp-burn-table', 'aria-label': 'CP burn-rate observations' },
        h('thead', null, h('tr', null, heading('lane', 'Lane'), heading('rate', 'tok/min'), heading('usd', '$/hr'), h('th', { scope: 'col' }, 'Top card'), h('th', { scope: 'col' }, 'Top model'))),
        h('tbody', null, renderRow(rowData(spend?.total || {}, true)), ...rows.map(renderRow)))),
    validRate(tokens?.unattributed_tokens_per_min) && tokens.unattributed_tokens_per_min > 0 ? h('div', { className: 'hermes-tp-note', 'data-burn-unattributed': '' }, `Unattributed: ${fmt(tokens.unattributed_tokens_per_min)} tok/min`) : null)
}
