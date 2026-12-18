// Throughput panel tabs, filters and section composition.
import { useState, useEffect, useMemo, createElement as h } from 'react'
import { DEFAULT_BURST, capRate } from './throttle-model.js'
import { colorFor, legendClick, nowWindow, visibleGateways } from './series.js'
import { computeHistoricEfficiency, computeWindowScorecard, controlsBadge } from './efficiency.js'
import { Chart, EfficiencyChart, Scorecard, Seg } from './charts.js'
import { GROUPS, RANGES, UNITS } from './constants.js'
import { ValueChart } from './value-chart.js'
import { SweeperChart, hasAgySweeper } from './sweeper-chart.js'
import { BreakdownsView, ConcurrencyGuidance } from './breakdowns.js'
import { ForecastSection, TokenTiles } from './throttle-controls.js'
import { BurnRateTable } from './burn-rate.js'
import { TokenWasteStrip } from './waste.js'
const PANEL_TABS = [['overview', 'Overview'], ['breakdowns', 'Breakdowns'], ['controls', 'Controls']]

// `payload` is the selected range's data, or null while it loads / after it failed (`status` says which); the
// previous range's data is never drawn under the new range's label. `frame` (the last good payload, any range)
// only supplies the gateway list for the legend, so the controls stay usable meanwhile.
export function Panel({ spend = null, burnTokens = null, attrition = null, payload, frame = payload, status = null, modelPayload = null, modelFrame = null, modelStatus = null, modelFilter = { solo: null, hidden: [] }, setModelFilter, view, setView, filter, setFilter, onHoverRange, throttle = null, onLimit = null, limitBusy = false, throttleError = null, budget = null, burstPick = DEFAULT_BURST, setBurstPick = () => {}, onBurst = null, onEndBurst = null, burstError = null, valuePayload = null, sinkPayload = null, sinkStatus = null, sweeperPayload = null, onOverride = null, onCalibrationCandidates = null, overrideBusy = false, overrideError = null, activeTab, setActiveTab, grafanaLink = null }) {
  const [localTab, setLocalTab] = useState('overview')
  const rawTab = activeTab ?? localTab
  const pickTab = setActiveTab ?? setLocalTab
  const [syncIdx, setSyncIdx] = useState(null)
  const [wasteOpen, setWasteOpen] = useState(false)
  useEffect(() => { setSyncIdx(null) }, [view.range, rawTab])

  const colors = useMemo(() => colorFor(frame.gateways), [frame.gateways])
  const gws = visibleGateways(frame.gateways, filter)
  const models = modelFrame?.models || modelPayload?.models || []
  const modelColors = useMemo(() => colorFor(models), [models.join(',')])
  const modelGws = visibleGateways(models, modelFilter)
  const set = (k) => (v) => setView({ ...view, [k]: v })
  // The limit counts in+out tokens over every gateway: it is only comparable with the unfiltered in+out chart.
  const filtered = view.by === 'model' ? !!modelFilter.solo || modelFilter.hidden.length > 0 : !!filter.solo || filter.hidden.length > 0
  const cap = view.cache || filtered ? null : capRate(throttle, view.unit)
  const concurrency = throttle?.concurrency_guidance || payload?.concurrency_guidance || valuePayload?.concurrency_guidance || null
  const hasProductCards = Boolean(payload?.product_cards_out)
  const eff = useMemo(() => payload ? computeHistoricEfficiency(payload, valuePayload, gws, view) : null, [payload, valuePayload, gws.join(','), view.range, view.cache, view.unit])
  const scorecard = useMemo(() => payload && eff ? computeWindowScorecard(payload, valuePayload, gws, view, eff) : null, [payload, valuePayload, gws.join(','), view.range, view.cache, view.unit, eff])
  const ctlBadge = controlsBadge(throttle)
  const showControlsTab = Boolean(throttle || concurrency || budget)
  const visibleTabs = PANEL_TABS.filter(([id]) => id !== 'controls' || showControlsTab)
  const tab = rawTab === 'controls' && !showControlsTab ? 'overview' : rawTab

  const tokenGroupingToggle = h(Seg, { label: 'Token grouping', value: view.by || 'gateway', options: GROUPS, onPick: set('by') })

  return h('div', { className: 'hermes-tp', 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-tp-top' },
      h('div', { className: 'hermes-tp-titlewrap' },
        h('h2', null, 'Efficiency & Throughput'),
        grafanaLink ? h('span', { className: 'hermes-tp-grafinline' }, grafanaLink) : null),
      h('div', { className: 'hermes-tp-ctl' },
        h(Seg, { label: 'Range', value: view.range, options: RANGES, onPick: set('range'), onHover: onHoverRange }),
        h(Seg, { label: 'Unit', value: view.unit, options: UNITS, onPick: set('unit'), render: (u) => '/' + u }),
        h(Seg, { label: 'Tokens', value: view.cache, options: [false, true], onPick: set('cache'), render: (c) => (c ? '+cache' : 'in+out') }))),
    h('div', { className: 'hermes-tp-tabs', role: 'tablist', 'aria-label': 'Throughput views' },
      visibleTabs.map(([id, label], idx) => h('button', {
        key: id, type: 'button', role: 'tab', 'data-tab': id,
        id: `hermes-tp-tab-${id}`,
        'aria-selected': tab === id,
        'aria-controls': `hermes-tp-panel-${id}`,
        className: `hermes-tp-tab${tab === id ? ' is-on' : ''}`,
        onClick: () => pickTab(id),
        onKeyDown: (e) => {
          if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
            e.preventDefault()
            const next = visibleTabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + visibleTabs.length) % visibleTabs.length]
            pickTab(next[0])
          }
        }
      },
        label,
        id === 'controls' && ctlBadge
          ? h('span', { className: `hermes-tp-tabbadge is-${ctlBadge.tone}`, 'data-controls-badge': '' }, ctlBadge.text)
          : null))),
    h('div', { role: 'tabpanel', id: `hermes-tp-panel-${tab}`, 'aria-labelledby': `hermes-tp-tab-${tab}` },
    tab === 'overview' ? [
      payload && scorecard ? h(Scorecard, { key: 'scorecard', scorecard }) : null,
      h(TokenWasteStrip, { key: 'token-waste', attrition, range: view.range, expanded: wasteOpen, onToggle: () => setWasteOpen((v) => !v) }),
      h('div', { key: 'gw-legend', className: 'hermes-tp-legend' },
        h('button', { type: 'button', 'data-gw': 'all', className: !filter.solo && !filter.hidden.length ? 'is-solo' : '', onClick: () => setFilter(legendClick(filter, 'all')) }, 'All gateways'),
        frame.gateways.map((g) => h('button', {
          key: g, type: 'button', 'data-gw': g,
          className: [filter.hidden.includes(g) ? 'is-off' : '', filter.solo === g ? 'is-solo' : ''].join(' ').trim(),
          onClick: (e) => setFilter(legendClick(filter, g, e.shiftKey))
        }, h('span', { className: 'hermes-tp-sw', style: { background: colors[g] } }), g)),
        h('span', { className: 'hermes-tp-hint' }, 'click = only \u00b7 \u21e7click = hide')),
      ...(payload ? [
        eff ? h(EfficiencyChart, { key: 'efficiency', eff, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        valuePayload ? h(ValueChart, { key: 'value', value: valuePayload, view, gws, colors, onOverride, onCalibrationCandidates, overrideBusy, overrideError, syncIdx, onSyncIdx: setSyncIdx }) : null,
        ...(view.by === 'model' ? [
          modelPayload ? h(Chart, {
            key: 'tokens-model', id: 'tokens', title: 'Tokens by model', up: 'tokens',
            upLabel: view.cache ? 'in+out+cache' : 'in+out',
            payload: modelPayload, view, gws: modelGws, colors: modelColors, cap,
            syncIdx, onSyncIdx: setSyncIdx, headerRight: tokenGroupingToggle
          },
            h('div', { className: 'hermes-tp-legend hermes-tp-sublegend', 'aria-label': 'Models' },
              h('button', { type: 'button', onClick: () => setModelFilter(legendClick(modelFilter, 'all')) }, 'All models'),
              models.map((m) => h('button', {
                key: m, type: 'button', 'data-model': m,
                className: [modelFilter.hidden.includes(m) ? 'is-off' : '', modelFilter.solo === m ? 'is-solo' : ''].join(' ').trim(),
                onClick: (e) => setModelFilter(legendClick(modelFilter, m, e.shiftKey))
              }, h('span', { className: 'hermes-tp-sw', style: { background: modelColors[m] } }), m))))
            : h('section', { key: 'model-pending', className: 'hermes-tp-chart hermes-tp-card' },
                h('div', { className: 'hermes-tp-chead' }, h('h3', null, 'Tokens by model'), h('span', { className: 'hermes-tp-chead-right' }, tokenGroupingToggle)),
                h('div', { className: 'hermes-tp-note hermes-tp-pending', role: 'status' }, modelStatus || `Loading models ${view.range}…`))
        ] : [
          h(Chart, {
            key: 'tokens', id: 'tokens', title: 'Tokens', up: 'tokens',
            upLabel: view.cache ? 'in+out+cache' : 'in+out',
            payload, view, gws, colors, cap,
            syncIdx, onSyncIdx: setSyncIdx, headerRight: tokenGroupingToggle
          })
        ]),
        sweeperPayload?.has_series ? h(SweeperChart, { key: 'compression', source: 'hermes', sweeper: sweeperPayload, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        sweeperPayload?.has_series && hasAgySweeper(sweeperPayload) ? h(SweeperChart, { key: 'agy-sweeper', source: 'agy', sweeper: sweeperPayload, view, syncIdx, onSyncIdx: setSyncIdx }) : null,
        h(Chart, {
          key: 'cards',
          id: 'cards',
          title: hasProductCards ? 'Product Cards' : 'Cards',
          up: hasProductCards ? 'product_cards_in' : 'cards_in',
          down: hasProductCards ? 'product_cards_out' : 'cards_out',
          upLabel: hasProductCards ? 'product created' : 'created',
          downLabel: hasProductCards ? 'product done' : 'done',
          overheadMetric: hasProductCards ? 'overhead_cards_out' : null,
          overheadSummary: hasProductCards ? payload.product_summary : null,
          payload, view, gws, colors, syncIdx, onSyncIdx: setSyncIdx
        }),
        h(Chart, { key: 'sessions', id: 'sessions', title: 'Sessions', up: 'sess_in', down: 'sess_out', upLabel: 'new', downLabel: 'ended', payload, view, gws, colors, syncIdx, onSyncIdx: setSyncIdx }),
        h('div', { className: 'hermes-tp-foot', key: 'foot' }, `Scorecard = full ${view.range} window (trends = 2nd half vs 1st half); chart rates = last ${nowWindow(view.range)} min; ${payload.bucket_s / 60} min buckets.`)
      ] : [h('div', { className: 'hermes-tp-note hermes-tp-pending', key: 'pending', role: 'status' }, status || `Loading ${view.range}\u2026`)])
    ] : tab === 'breakdowns' ? [
      h(BurnRateTable, { key: 'burn-rates', spend, tokens: burnTokens }),
      payload
        ? h(BreakdownsView, { key: 'breakdowns', payload, valuePayload, sinkPayload, sinkStatus, modelPayload, modelStatus, view, filter, setFilter, colors, modelColors, onOverride, overrideBusy, overrideError })
        : h('div', { key: 'pending', className: 'hermes-tp-note hermes-tp-pending', role: 'status' }, status || `Loading ${view.range}\u2026`)
    ] : [
      h('div', { key: 'controls', className: 'hermes-tp-controls-tab', 'data-panel-tab': 'controls' },
        throttle ? h(TokenTiles, { throttle, unit: view.unit, onLimit, busy: limitBusy, error: throttleError, budget, pick: burstPick, setPick: setBurstPick, onBurst, onEndBurst, burstError }) : null,
        concurrency ? h(ConcurrencyGuidance, { guidance: concurrency }) : null,
        budget ? h(ForecastSection, { budget, throttle, pick: burstPick, defaultOpen: true }) : null,
        !throttle && !concurrency && !budget ? h('div', { className: 'hermes-tp-note hermes-tp-pending' }, 'No spend controls or budget data reported by this gateway.') : null)
    ]))
}