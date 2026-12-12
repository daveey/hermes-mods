import { useRef, useState, useEffect, createElement as h } from 'react'
import { STATUSBAR_AREAS, PALETTE_AREA } from '@hermes/plugin-sdk'
import { Throughput } from './throughput.js'
import { TITLEBAR_SPAN, TOGGLE_EVENT } from './constants.js'
import { CSS } from './styles.js'
import { SessionValuePill } from './session-value.js'
import { setGrafanaOs } from './grafana.js'
// Desktop entrypoint and compatibility facade (touches plugin.js so watchPreviewFile hot-reloads sibling modules). Requires sibling-module-capable core.
import * as sdk from '@hermes/plugin-sdk'


// Additive plugin-owned area protocol, shared with lanes; no dependency on it.
export function stripArea() {
  const key = Symbol.for('hermes.lanes.stripRight.v1')
  return globalThis[key] ||= { hosts: new Set(), item: null, listeners: new Set(),
    notify() { for (const fn of [...this.listeners]) fn() } }
}

// The lease is released only after the old placement has committed its unmount.
// Two independently committed roots must never each run Throughput's subscriptions.
export function ExclusiveChip({ ctx, component = Throughput }) {
  const area = stripArea(), token = useRef({}).current
  const [owned, setOwned] = useState(false)
  useEffect(() => {
    const acquire = () => {
      if (!area.lease) { area.lease = token; setOwned(true) }
    }
    area.listeners.add(acquire); acquire()
    return () => {
      area.listeners.delete(acquire)
      if (area.lease === token) { area.lease = null; area.notify() }
    }
  }, [area, token])
  return owned ? h(component, { ctx }) : null
}

export function ChipPlacement({ ctx, component }) {
  const area = stripArea()
  const [, update] = useState(0)
  useEffect(() => {
    const changed = () => update((n) => n + 1)
    area.listeners.add(changed)
    return () => area.listeners.delete(changed)
  }, [area])
  return area.hosts.size ? null : h(ExclusiveChip, { ctx, component })
}

export function registerStripChip(ctx, component = Throughput) {
  const area = stripArea()
  const item = { render: () => h(ExclusiveChip, { ctx, component }) }
  area.item = item; area.notify()
  return () => { if (area.item === item) { area.item = null; area.notify() } }
}

// Titlebar placement: hosts the chip (so the status-bar fallback and the lanes strip stand down) and takes the
// single-subscription lease like any other placement.
export function TitlebarHost({ ctx, component = Throughput }) {
  const area = stripArea(), token = useRef({}).current
  useEffect(() => {
    area.hosts.add(token); area.notify()
    return () => { area.hosts.delete(token); area.notify() }
  }, [area, token])
  return h(ExclusiveChip, { ctx, component: component === Throughput ? TitlebarThroughput : component })
}
const TitlebarThroughput = ({ ctx }) => h(Throughput, { ctx, placement: 'titlebar' })

export function titlebarTool(ctx, component) {
  return {
    id: 'throughput',
    label: 'Throughput',
    title: 'Throughput: tokens and cards done (rate now). Click for the panel; right-click: limit and raise',
    span: TITLEBAR_SPAN,
    className: 'hermes-tp-tool',
    icon: h(TitlebarHost, { ctx, component }),
    // The span trigger handles its descendants. The outer button handles keyboard and its own padding.
    onSelect: (event) => {
      if (!event || event.detail === 0 || (event.currentTarget && event.target === event.currentTarget)) window.dispatchEvent(new window.Event(TOGGLE_EVENT))
    }
  }
}

export default {
  id: 'throughput',
  name: 'Throughput',
  description: 'Titlebar chip + panel: tokens, sessions and cards per gateway over time.',
  register(ctx) {
    setGrafanaOs(ctx.os)
    const style = document.createElement('style')
    style.textContent = CSS + `.hermes-tp-tool{width:max-content!important;min-width:calc(${TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:min(540px,52vw)!important}`
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    // Titlebar, left of the llm-split chip; the status bar keeps a fallback for when no titlebar host is mounted.
    ctx.register({ id: 'titlebar-chip', area: 'titleBar.tools.right', order: 40, data: titlebarTool(ctx) })
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 7, render: () => h(ChipPlacement, { ctx }) })
    if (sdk.COMPOSER_AREAS?.underside) {
      ctx.register({ id: 'session-value', area: sdk.COMPOSER_AREAS.underside, order: 20, render: () => h(SessionValuePill, { ctx }) })
    }
    ctx.register({
      id: 'show-throughput',
      area: PALETTE_AREA,
      data: {
        id: 'show-throughput', label: 'Show throughput', keywords: ['throughput', 'tokens', 'cards', 'sessions', 'rate'],
        run: () => window.dispatchEvent(new window.Event('hermes-show-throughput'))
      }
    })
  }
}

export { GRAFANA_UID, SWEEPER_GRAFANA_UID, grafanaDashboardUrl, GrafanaLink } from './grafana.js'
export { POLL_MS, SNAPSHOT_EVENT, PUSH_TRUST_MS, SAFETY_MS, REWATCH_MS, REQUEST_TIMEOUT_MS, STORE_KEY, RANGES, UNITS, GROUPS, DEFAULT_VIEW, TITLEBAR_SPAN, TOGGLE_EVENT, SHOW_EVENT } from './constants.js'
export { validSeries, validValue, validSweeper, seriesQueryKey, valueQueryKey, sweeperQueryKey, valueItemQueryKey, pushCovers, applySnapshot } from './snapshots.js'
export { pickHubConnectionId, resolveFleetConnectionId, fleetRest } from './fleet.js'
export { loadView, saveView, fmt, fmtSigned, valueRateInUnit, colorFor, toRate, sampledSeconds, counts, recent, nowWindow, rateNow, visibleGateways, legendClick, layers, notReporting, timeLabel, unreportedBusy, fmtTok, chipNumbers } from './series.js'
export { efficiencyMetrics, computeHistoricEfficiency, computeWindowScorecard, computeGatewayBreakdown, computeModelBreakdown, controlsBadge } from './efficiency.js'
export { THROTTLE_RED, capRate, fmtDuration, burnScale, scopeText, scopeTitle, pacingState, pacingIsOff, budgetOffered, limitChoice, CHOICE_LABEL, tiles, accountRow, parseLimitK, BURST_FACTORS, BURST_HOURS, DEFAULT_BURST, BUDGET_COLORS, poolName, fmtFactor, fmtHours, burstFactor, burstText, projectionText, chartSeries, showPacing } from './throttle-model.js'
export { Scorecard, EfficiencyChart } from './charts.js'
export { CalibrationQueue, ValueChart } from './value-chart.js'
export { BudgetChart, BurstControl, ForecastSection, LimitControl, TokenTiles } from './throttle-controls.js'
export { ConcurrencyGuidance, BreakdownsView } from './breakdowns.js'
export { hasAgySweeper, SweeperChart } from './sweeper-chart.js'
export { Panel } from './panel.js'
export { ChipMenu, Throughput } from './throughput.js'
export { cardValueBadge, sessionValueSummary, SessionValuePill } from './session-value.js'
export { CSS } from './styles.js'
// Burn-rate strip is owned by the throughput controller's sibling module.
