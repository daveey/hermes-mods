/**
 * Hermes Auto-Vetter Desktop Plugin (`desktop-plugins/vetter`):
 * - Titlebar chip (`titleBar.tools.right`, order 45) showing health dot, sparkline, rolling vet/m rate, and queue badge.
 * - Popover history panel with 5-metric health strip, range & filter controls, expandable run rationale/sources,
 *   and inline Agree / Disagree (+ optional Recall card to Inbox) spot-check feedback.
 * - Command palette entry `inbox.showVetter` ("Show Auto-Vetter History").
 *
 * Self-contained single-file ES module (no relative imports — loaded via Blob URL in Hermes Desktop).
 * Backend endpoints live on the `inbox` plugin (`/api/plugins/inbox/vetting/*`).
 */
import * as sdk from '@hermes/plugin-sdk'
import { useValue } from '@hermes/plugin-sdk'
import { useEffect } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { ID, PALETTE_AREA, VETTER_SHOW_EVENT, VETTER_TITLEBAR_SPAN, VETTER_TOGGLE_EVENT, VETTING_POLL_MS, createStore, formatVetRate, isHidden, log, syncVetterStyle, vettingHealthStatus, vettingQueueCounts, vettingSparkValues, vettingTooltipText } from './core.js'
import { VetterHistoryPanel, VetterSpark } from './history-panel.js'
export { INBOX_REFRESH_EVENT, PALETTE_AREA, VETTER_CHIP_CSS, VETTER_SHOW_EVENT, VETTER_STYLE_ATTR, VETTER_TITLEBAR_SPAN, VETTER_TOGGLE_EVENT, VETTING_FILTERS, VETTING_POLL_MS, VETTING_RANGES, ago, createStore, extractVettingMetrics, formatVetCost, formatVetLatency, formatVetPct, formatVetRate, formatVetTokens, inboxVettingRest, onScopedSelectAllKeyDown, selectElementText, syncVetterStyle, toUnixSec, vettingDownstreamMeta, vettingHealthStatus, vettingOutcomeMeta, vettingQueueCounts, vettingSparkValues, vettingTooltipText } from './core.js'
export { VetterHistoryPanel, VetterSpark } from './history-panel.js'

export function VetterTitlebarChip({ store, placement = 'titlebar' }) {
  const summary = useValue(store.$vettingSummary)
  const loading = useValue(store.$vettingSummaryLoading)
  const error = useValue(store.$vettingSummaryError)
  const open = useValue(store.$vettingOpen)

  useEffect(() => {
    void store.fetchVettingSummary()
    const timer = typeof setInterval === 'function'
      ? setInterval(() => { if (!isHidden()) void store.fetchVettingSummary() }, VETTING_POLL_MS)
      : null
    const onToggle = () => store.toggleVettingOpen()
    const onShow = () => store.setVettingOpen(true)
    if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener(VETTER_TOGGLE_EVENT, onToggle)
      window.addEventListener(VETTER_SHOW_EVENT, onShow)
    }
    return () => {
      if (timer != null && typeof clearInterval === 'function') clearInterval(timer)
      if (typeof window !== 'undefined' && window.removeEventListener) {
        window.removeEventListener(VETTER_TOGGLE_EVENT, onToggle)
        window.removeEventListener(VETTER_SHOW_EVENT, onShow)
      }
    }
  }, [store])

  const health = vettingHealthStatus(summary, { error })
  const rateText = formatVetRate(summary, { loading, error })
  const q = vettingQueueCounts(summary)
  const sparkVals = vettingSparkValues(summary)
  const tip = vettingTooltipText(summary, { loading, error })
  const inTitlebar = placement === 'titlebar'

  const chipNode = jsxs(inTitlebar ? 'span' : 'button', {
    ...(inTitlebar ? {} : { type: 'button', onClick: () => store.toggleVettingOpen() }),
    className: 'hermes-vet-tbchip',
    'data-slot': 'vetter-titlebar-chip',
    'data-health': health,
    'aria-label': `Auto-Vetter: ${rateText}`,
    title: tip,
    children: [
      jsx('span', { className: 'hermes-vet-dot', 'data-slot': 'vetter-health-dot', 'data-health': health, 'aria-hidden': 'true' }),
      jsx(VetterSpark, { values: sparkVals }),
      jsx('span', { 'data-slot': 'vetter-rate', children: rateText }),
      q.total > 0
        ? jsx('span', { className: 'hermes-vet-queue', 'data-slot': 'vetter-queue', children: `· ${q.total}q` })
        : null
    ]
  })

  const PopoverComp = sdk.Popover
  const PopoverTriggerComp = sdk.PopoverTrigger
  const PopoverContentComp = sdk.PopoverContent
  if (PopoverComp && PopoverTriggerComp && PopoverContentComp) {
    const stop = e => e.stopPropagation()
    return jsxs(PopoverComp, {
      open,
      onOpenChange: v => store.setVettingOpen(v),
      children: [
        jsx(PopoverTriggerComp, { asChild: true, children: chipNode }),
        jsx(PopoverContentComp, {
          onOpenAutoFocus: e => e.preventDefault(),
          side: inTitlebar ? 'bottom' : 'top',
          align: 'end',
          sticky: 'always',
          'aria-label': 'Auto-Vetter History',
          onFocus: stop,
          onClick: stop,
          onPointerDown: stop,
          onPointerMove: stop,
          onPointerUp: stop,
          onKeyDown: e => { if (e.key !== 'Escape') e.stopPropagation() },
          onFocusOutside: e => e.preventDefault(),
          style: { width: 'min(680px, calc(100vw - 24px))', maxHeight: '84vh', overflowY: 'auto', padding: 0 },
          children: jsx(VetterHistoryPanel, { store })
        })
      ]
    })
  }

  return jsxs('span', {
    'data-slot': 'vetter-chip-wrap',
    children: [
      chipNode,
      open ? jsx(VetterHistoryPanel, { store }) : null
    ]
  })
}

export function vetterTitlebarTool(store) {
  return {
    id: 'vetter',
    label: 'Auto-Vetter',
    title: 'Auto-Vetter rate & history. Click to inspect decisions and spot-check.',
    span: VETTER_TITLEBAR_SPAN,
    className: 'hermes-vet-tool',
    icon: jsx(VetterTitlebarChip, { store, placement: 'titlebar' }),
    onSelect: event => {
      if (!event || event.detail === 0 || (event.currentTarget && event.target === event.currentTarget)) {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
          window.dispatchEvent(new window.Event(VETTER_TOGGLE_EVENT))
        } else {
          store.toggleVettingOpen()
        }
      }
    }
  }
}

export default {
  id: ID,
  name: 'Auto-Vetter',
  description: 'Titlebar rate chip, health strip, and spot-check history for Auto-Vetter.',
  register(ctx) {
    const store = createStore(ctx)
    if (typeof window !== 'undefined') window.__vetter = { store }
    syncVetterStyle(true)
    ctx.onDispose?.(() => syncVetterStyle(false))
    ctx.onDispose?.(() => store.dispose())
    // Auto-Vetter titlebar chip (right of throughput order 40, left of llm-split order 50)
    ctx.register({ id: 'vetter-titlebar-chip', area: 'titleBar.tools.right', order: 45, data: vetterTitlebarTool(store) })
    const showVetter = () => {
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
        window.dispatchEvent(new window.Event(VETTER_SHOW_EVENT))
      } else {
        store.setVettingOpen(true)
      }
    }
    ctx.register({
      id: 'show-vetter',
      area: PALETTE_AREA,
      data: {
        id: 'inbox.showVetter',
        action: 'inbox.showVetter',
        title: 'Show Auto-Vetter History',
        label: 'Show Auto-Vetter History',
        keywords: ['vetter', 'autovet', 'vet', 'history', 'inbox'],
        handler: showVetter,
        onSelect: showVetter,
        run: showVetter
      }
    })
    log('registered')
  }
}
