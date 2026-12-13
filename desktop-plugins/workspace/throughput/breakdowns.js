// Fleet concurrency guidance and efficiency breakdown tables.
import { createElement as h, useState, useEffect, useRef, useMemo } from 'react'
import { finiteMetric, fmt, fmtSigned, legendClick, timeLabel, visibleGateways } from './series.js'
import { computeGatewayBreakdown, computeModelBreakdown, efficiencyMetrics } from './efficiency.js'
import { validValue } from './snapshots.js'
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
          h('thead', null, h('tr', null, ['Lane', 'Run tokens', 'Classified %', 'Merged PRs', 'Net Val', 'Val/Mtok'].map((label) => h('th', { key: label }, label)))),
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