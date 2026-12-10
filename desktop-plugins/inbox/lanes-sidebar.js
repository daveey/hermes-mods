// Inbox lanes-sidebar: static acyclic module; registration remains in plugin.js.

import {
  host,
  useValue
} from '@hermes/plugin-sdk'

import {
  jsx,
  jsxs
} from 'react/jsx-runtime'

import {
  C,
  EMPTY_LOOPS_ATOM,
  FALLBACK_BOOL_ATOM,
  LOOPS_PATH,
  buildSidebarLaneRows,
  fmtLaneTokensPerMin,
  fmtStaleAge,
  isAuxiliaryDesktopWindow,
  isPortalShellActive
} from './aurora-client.js'

export function TitlebarNavTabs({ store }) {
  const onLoopsRoute = useValue(store.$onLoopsRoute || FALLBACK_BOOL_ATOM)
  const currentRoutePath = useValue(store.$currentRoutePath || FALLBACK_BOOL_ATOM)
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const laneDeckOpen = Boolean(useValue(store.$laneDeckOpen || FALLBACK_BOOL_ATOM))
  const laneDeckAutoHidden = Boolean(useValue(store.$laneDeckAutoHidden || FALLBACK_BOOL_ATOM))
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)

  if (isAuxiliaryDesktopWindow() || isPortalShellActive()) return null

  const onLoops = Boolean(onLoopsRoute || currentRoutePath === LOOPS_PATH)
  const deckActive = Boolean(laneDeckOpen && !laneDeckAutoHidden && !onLoops)
  const loopsList = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const extraList = Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []
  const runningLoops = loopsList.reduce((acc, l) => acc + (Number(l?.running ?? l?.active_runs ?? 0) || 0), 0)
    + extraList.reduce((acc, l) => acc + (Number(l?.running ?? l?.active_runs ?? 0) || 0), 0)
  const loopsBadge = runningLoops > 0 ? `${runningLoops}↻` : loopsList.length > 0 ? `${loopsList.length}↻` : ''

  const pillStyle = active => ({
    display: 'inline-flex',
    alignItems: 'center',
    gap: 5,
    height: 22,
    padding: '0 9px',
    borderRadius: 6,
    fontSize: '0.75rem',
    fontWeight: active ? 600 : 500,
    lineHeight: 1,
    cursor: 'pointer',
    whiteSpace: 'nowrap',
    border: active
      ? `1px solid color-mix(in srgb, var(--foreground) 18%, ${C.border})`
      : `1px solid ${C.border}`,
    background: active ? 'color-mix(in srgb, var(--foreground) 10%, transparent)' : 'color-mix(in srgb, var(--foreground) 3%, transparent)',
    color: active ? 'var(--foreground)' : C.muted
  })

  return jsxs('div', {
    'data-slot': 'inbox-titlebar-nav',
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: 6,
      marginLeft: 6,
      WebkitAppRegion: 'no-drag'
    },
    children: [
      jsxs('button', {
        type: 'button',
        'data-slot': 'loops-nav-pill',
        'data-action': 'open-loops',
        'aria-pressed': onLoops ? 'true' : 'false',
        title: 'Repo & Campaign Loops (⌘⇧L)',
        style: pillStyle(onLoops),
        onPointerDown: e => e?.stopPropagation?.(),
        onClick: () => store.openLoopsPortfolio?.(),
        children: [
          jsx('span', { children: 'Loops' }),
          loopsBadge
            ? jsx('span', {
                'data-slot': 'loops-nav-badge',
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  height: 15,
                  padding: '0 4px',
                  borderRadius: 999,
                  fontSize: '0.625rem',
                  fontWeight: 650,
                  fontVariantNumeric: 'tabular-nums',
                  background: runningLoops > 0 ? 'color-mix(in srgb, #22c55e 18%, transparent)' : 'color-mix(in srgb, var(--foreground) 8%, transparent)',
                  color: runningLoops > 0 ? '#22c55e' : C.muted
                },
                children: loopsBadge
              })
            : null
        ]
      }),
      loopsList.length > 0
        ? jsxs('button', {
            type: 'button',
            'data-slot': 'lane-deck-nav-pill',
            'data-action': 'toggle-lane-deck',
            'aria-pressed': deckActive ? 'true' : 'false',
            title: deckActive ? 'Hide Right-Column Lane Deck' : 'Show Right-Column Lane Deck (3-Column View)',
            style: pillStyle(deckActive),
            onPointerDown: e => e?.stopPropagation?.(),
            onClick: () => {
              if (onLoops) {
                store.selectSidebarLane?.(typeof selectedLane === 'string' && selectedLane ? selectedLane : loopsList[0]?.lane)
                return
              }
              store.toggleLaneDeck?.()
            },
            children: [
              jsx('span', { children: 'Lane Deck' }),
              typeof selectedLane === 'string' && selectedLane
                ? jsx('span', {
                    style: {
                      fontSize: '0.625rem',
                      fontWeight: 650,
                      color: deckActive ? 'var(--accent)' : C.muted
                    },
                    children: selectedLane
                  })
                : null
            ]
          })
        : null
    ]
  })
}

// ── Sidebar Lanes Section (`sidebar.sections`) ──────────────────────────────

export const LANES_GRID_COLS = 'minmax(0, 1fr) 24px 24px 28px 26px 36px'

export function LanesSidebarSection({ store }) {
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const loopsGateway = useValue(store.$loopsGateway || FALLBACK_BOOL_ATOM)
  const attention = useValue(store.$attention)
  const asksHealthy = useValue(store.$asksHealthy || FALLBACK_BOOL_ATOM)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const asksStale = Boolean(asksMeta && asksMeta.stale)
  const lanesOpen = Boolean(useValue(store.$lanesOpen || FALLBACK_BOOL_ATOM))
  const onLoopsRoute = useValue(store.$onLoopsRoute || FALLBACK_BOOL_ATOM)
  const currentRoutePath = useValue(store.$currentRoutePath || FALLBACK_BOOL_ATOM)
  const loopsMode = useValue(store.$loopsMode || FALLBACK_BOOL_ATOM)
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  const actionBusy = useValue(store.$loopActionBusy || FALLBACK_BOOL_ATOM)
  const laneDeckOpen = Boolean(useValue(store.$laneDeckOpen || FALLBACK_BOOL_ATOM))
  const laneDeckAutoHidden = Boolean(useValue(store.$laneDeckAutoHidden || FALLBACK_BOOL_ATOM))
  const laneDeckMode = useValue(store.$laneDeckMode || FALLBACK_BOOL_ATOM)
  const focusedSid = useValue(host.state?.focusedStoredSessionId || FALLBACK_BOOL_ATOM)

  const rows = buildSidebarLaneRows({
    loopsData,
    loopsGateway: typeof loopsGateway === 'string' ? loopsGateway : '',
    attention,
    asksHealthy,
    matchLoopForEntry: store.matchLoopForEntry
  })
  if (!rows.length) return null

  const onLoops = Boolean(onLoopsRoute || currentRoutePath === LOOPS_PATH)
  const deckVisible = Boolean(laneDeckOpen && !laneDeckAutoHidden)
  const totalRunning = rows.reduce((s, r) => s + r.running, 0)
  const totalOpenTasks = rows.reduce((s, r) => s + r.openTasks, 0)
  const rowMaxSum = rows.reduce((s, r) => s + (!r.isPaused && r.maxSlots != null ? r.maxSlots : 0), 0)
  const cappedRunning = rows.reduce((s, r) => s + (!r.isPaused && r.maxSlots != null ? r.running : 0), 0)
  const uncappedRunning = rowMaxSum > 0 ? Math.max(0, totalRunning - cappedRunning) : 0
  const fleetCap = Number(loopsData?.fleet_saturation?.total_cap ?? 0) || 0
  const totalMaxSlots = rowMaxSum > 0 ? rowMaxSum : fleetCap
  const headerRunText = totalMaxSlots > 0
    ? (uncappedRunning > 0 ? `${cappedRunning}/${totalMaxSlots}↻ +${uncappedRunning}` : `${totalRunning}/${totalMaxSlots}↻`)
    : `${totalRunning}↻`
  const headerRunTitle = totalMaxSlots > 0
    ? (uncappedRunning > 0
        ? `${cappedRunning} running of ${totalMaxSlots} capped slots + ${uncappedRunning} uncapped (${totalRunning} total)`
        : `${totalRunning} running of ${totalMaxSlots} active max slots`)
    : `${totalRunning} running`
  const throttledCount = rows.filter(r => r.isThrottled).length
  const totalNeedsYou = rows.reduce((s, r) => s + r.needsYou, 0)
  const fleetStarved = Array.isArray(loopsData?.fleet_saturation?.starved_lanes)
    ? loopsData.fleet_saturation.starved_lanes.filter(Boolean)
    : rows.filter(r => r.hasLoop && r.isStarved).map(r => r.lane)

  const colHdrStyle = align => ({
    textAlign: align,
    fontSize: '0.575rem',
    fontWeight: 600,
    letterSpacing: '0.06em',
    textTransform: 'uppercase',
    color: 'var(--ui-text-tertiary, var(--muted-foreground))',
    lineHeight: 1.2,
    userSelect: 'none',
    whiteSpace: 'nowrap'
  })

  return jsxs('div', {
    'data-slot': 'sidebar-lanes-section',
    className: 'shrink-0 p-0 pb-1',
    children: [
      jsxs('div', {
        className: 'group/section flex shrink-0 items-center justify-between pb-1 pt-1.5',
        children: [
          jsxs('div', {
            style: { display: 'flex', minWidth: 0, alignItems: 'center', gap: 4 },
            children: [
              jsxs('button', {
                type: 'button',
                'data-slot': 'lanes-section-header',
                'data-action': 'open-loops-portfolio',
                'aria-pressed': (deckVisible && laneDeckMode === 'portfolio') || (onLoops && loopsMode === 'portfolio') ? 'true' : 'false',
                title: 'Show All Lanes Fleet Matrix in Right Column (keeps Middle Chat open)',
                onClick: () => (store.openLaneDeckPortfolio ? store.openLaneDeckPortfolio() : store.openLoopsPortfolio?.()),
                className: 'flex min-w-0 items-center gap-1.5 pl-2 bg-transparent text-left leading-none cursor-pointer',
                style: { border: 0, paddingRight: 2 },
                children: [
                  jsx('span', {
                    'aria-hidden': 'true',
                    className: 'dither inline-block size-2 shrink-0 rounded-[1px]',
                    style: { color: 'var(--theme-primary, var(--accent))' }
                  }),
                  jsx('span', {
                    className: 'shrink-0 text-[0.64rem] font-semibold uppercase tracking-[0.16em] text-(--theme-primary)',
                    children: 'Lanes'
                  }),
                  (totalRunning > 0 || totalMaxSlots > 0)
                    ? jsx('span', {
                        'data-slot': 'lanes-header-running',
                        title: headerRunTitle,
                        style: {
                          fontSize: '0.64rem',
                          fontWeight: 650,
                          color: totalRunning > 0 ? '#22c55e' : C.muted,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: headerRunText
                      })
                    : null,
                  totalOpenTasks > 0
                    ? jsx('span', {
                        'data-slot': 'lanes-header-total-tasks',
                        title: `${totalOpenTasks} total open task${totalOpenTasks === 1 ? '' : 's'} across all lanes`,
                        style: {
                          fontSize: '0.62rem',
                          fontWeight: 600,
                          color: C.muted,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: `· ${totalOpenTasks}`
                      })
                    : null,
                  throttledCount > 0
                    ? jsx('span', {
                        'data-slot': 'lanes-header-throttled',
                        title: `${throttledCount} lane${throttledCount === 1 ? '' : 's'} concurrency-throttled`,
                        style: {
                          padding: '1px 4px',
                          borderRadius: 4,
                          background: 'color-mix(in srgb, #f59e0b 16%, transparent)',
                          color: '#f59e0b',
                          fontSize: '0.58rem',
                          fontWeight: 700,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: `${throttledCount} throt`
                      })
                    : null
                ]
              }),
              totalNeedsYou > 0
                ? jsx('button', {
                    type: 'button',
                    'data-slot': 'lanes-header-needs-you',
                    'data-action': 'open-attention-from-lanes',
                    'data-stale': asksStale ? 'true' : undefined,
                    title: asksStale
                      ? `Cached snapshot (${fmtStaleAge(asksMeta?.lastSyncedAt) || 'stale'}) — ${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} (not live)`
                      : `Open Attention Inbox — ${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} needing you (⌘⇧I)`,
                    onClick: e => {
                      e?.stopPropagation?.()
                      store.openInboxTab?.()
                    },
                    style: {
                      border: 0,
                      padding: '1px 5px',
                      borderRadius: 999,
                      background: asksStale
                        ? 'color-mix(in srgb, #f59e0b 18%, transparent)'
                        : 'color-mix(in srgb, #ef4444 18%, transparent)',
                      color: asksStale ? '#f59e0b' : '#ef4444',
                      fontSize: '0.6rem',
                      fontWeight: 700,
                      fontVariantNumeric: 'tabular-nums',
                      whiteSpace: 'nowrap',
                      lineHeight: 1.2,
                      cursor: 'pointer'
                    },
                    children: asksStale
                      ? `${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} (stale)`
                      : `${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'}`
                  })
                : null
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 3, flexShrink: 0 },
            children: [
              fleetStarved.length > 0
                ? jsx('button', {
                    type: 'button',
                    'data-slot': 'lanes-header-saturate',
                    'data-action': 'saturate-fleet',
                    title: `Refill ${fleetStarved.length} lane${fleetStarved.length === 1 ? '' : 's'} below activity floor (${fleetStarved.join(', ')})`,
                    disabled: Boolean(actionBusy),
                    onClick: e => {
                      e?.stopPropagation?.()
                      void store.saturateLoops?.()
                    },
                    style: {
                      padding: '0 5px',
                      borderRadius: 4,
                      border: '1px solid color-mix(in srgb, var(--foreground) 14%, transparent)',
                      background: 'transparent',
                      color: '#f59e0b',
                      fontSize: '0.58rem',
                      fontWeight: 600,
                      fontVariantNumeric: 'tabular-nums',
                      cursor: actionBusy ? 'default' : 'pointer',
                      whiteSpace: 'nowrap',
                      lineHeight: 1.4
                    },
                    children: actionBusy === 'saturate:all' ? 'Saturating…' : 'Saturate'
                  })
                : null,
              jsx('button', {
                type: 'button',
                'data-slot': 'lanes-section-toggle',
                'data-action': 'toggle-lanes-section',
                'aria-label': lanesOpen ? 'Collapse Lanes' : 'Expand Lanes',
                'aria-expanded': lanesOpen ? 'true' : 'false',
                title: lanesOpen ? 'Collapse Lanes list' : 'Expand Lanes list',
                onClick: e => {
                  e?.stopPropagation?.()
                  store.toggleLanesOpen?.()
                },
                className: 'grid size-5 shrink-0 place-items-center rounded text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground cursor-pointer',
                style: { border: 0, background: 'transparent', fontSize: '0.6875rem', marginRight: 2 },
                children: lanesOpen ? '▾' : '▸'
              })
            ]
          })
        ]
      }),
      lanesOpen
        ? jsxs('div', {
            'data-slot': 'lanes-section-list',
            className: 'scrollbar-fade flex max-h-72 flex-col gap-px overflow-x-hidden overflow-y-auto overscroll-contain pb-1.75 compact:max-h-none compact:overflow-visible',
            children: [
              jsxs('div', {
                'data-slot': 'lanes-column-headers',
                'aria-hidden': 'true',
                style: {
                  display: 'grid',
                  gridTemplateColumns: LANES_GRID_COLS,
                  columnGap: 5,
                  alignItems: 'center',
                  padding: '1px 8px 3px'
                },
                children: [
                  jsx('span', { style: { ...colHdrStyle('left'), paddingLeft: 14 }, children: 'lane' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Running processes now', children: 'run' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Max concurrent slots', children: 'max' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Total open tasks (running + ready + scheduled + blocked)', children: 'tot' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Cards waiting for human input', children: 'asks' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Tokens per minute', children: 'tok/m' })
                ]
              }),
              ...rows.map(row => {
                const tpmCell = fmtLaneTokensPerMin(row.tokensPerMin)
                const focusedLane = typeof focusedSid === 'string' && focusedSid && store.matchLaneForSessionId
                  ? store.matchLaneForSessionId(focusedSid)
                  : ''
                const active = Boolean(
                  (selectedLane === row.lane && ((deckVisible && laneDeckMode !== 'portfolio') || (onLoops && loopsMode === 'detail')))
                  || (!onLoops && laneDeckMode !== 'portfolio' && focusedLane === row.lane)
                )
                const blkCount = Math.max(row.blocked, row.cbTripped)
                const dotColor = (row.needsYou > 0 || row.isCiRed)
                  ? '#ef4444'
                  : (row.isThrottled || row.isPaused || row.isStuck)
                    ? '#f59e0b'
                    : row.running > 0
                      ? '#22c55e'
                      : 'var(--ui-text-quaternary, rgba(255,255,255,0.28))'
                const utilPct = row.maxSlots != null && row.maxSlots > 0
                  ? Math.round((row.running / row.maxSlots) * 100)
                  : null
                const tipParts = [
                  row.title,
                  row.isCiRed ? 'main CI red' : null,
                  row.maxSlots != null
                    ? `${row.running}/${row.maxSlots} running${utilPct !== null ? ` (${utilPct}%)` : ''}`
                    : `${row.running} running`,
                  row.openTasks > 0 ? `${row.openTasks} total open task${row.openTasks === 1 ? '' : 's'}` : null,
                  (!row.isPaused && row.running === 0 && row.ready === 0 && (row.scheduled || 0) === 0) ? 'no tasks running or scheduled' : null,
                  row.floorVal !== null ? `floor ${row.floorVal} (${row.running}+${row.ready})` : null,
                  row.tier ? `tier: ${row.tier}` : null,
                  row.researchCap !== null
                    ? `R:${row.researchCap}${row.redMainResearchActive ? ' (red-main active)' : ''}`
                    : null,
                  row.backlog ? `backlog ${row.backlog.ideas}/${row.backlog.proposed}/${row.backlog.active}` : null,
                  row.concAttr && row.concAttr.kind !== 'default' ? row.concAttr.tooltip : null,
                  row.needsYou > 0 ? `${row.needsYou} needing your input` : null,
                  row.isThrottled ? `throttled${row.throttleReason ? `: ${row.throttleReason}` : ''}` : null,
                  blkCount > 0 ? `${blkCount} blocked${row.cbTripped > 0 ? ` (${row.cbTripped} CB tripped)` : ''}` : null,
                  row.tokensPerMin > 0 ? `${tpmCell} tok/m` : null,
                  row.isPaused ? 'paused' : null
                ].filter(Boolean)

                const cellNumStyle = (color, weight = 400, opacity = 1) => ({
                  textAlign: 'right',
                  fontSize: '0.6875rem',
                  fontWeight: weight,
                  fontVariantNumeric: 'tabular-nums',
                  color,
                  opacity,
                  whiteSpace: 'nowrap',
                  lineHeight: 1.2
                })

                const mainRow = jsxs(
                  'button',
                  {
                    type: 'button',
                    'data-slot': 'lane-table-row',
                    'data-lane': row.lane,
                    'data-active': active ? 'true' : undefined,
                    'data-ci-red': row.isCiRed ? 'true' : undefined,
                    'data-throttled': row.isThrottled ? 'true' : undefined,
                    'data-burst': row.isBurstActive ? 'true' : undefined,
                    'data-needs-you': row.needsYou > 0 ? 'true' : undefined,
                    title: tipParts.join(' · '),
                    onClick: () => (store.selectSidebarLane ? store.selectSidebarLane(row.lane) : store.openLoopDetail?.(row.lane, 'progress')),
                    className: `group/contrib-row w-full min-h-[1.625rem] rounded-md pl-2 pr-2 bg-transparent text-left cursor-pointer hover:bg-(--chrome-action-hover) focus-visible:bg-(--chrome-action-hover) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/40${active ? ' bg-(--ui-control-active-background,var(--chrome-action-hover))' : ''}`,
                    style: {
                      display: 'grid',
                      gridTemplateColumns: LANES_GRID_COLS,
                      columnGap: 5,
                      alignItems: 'center',
                      border: 0,
                      ...(active
                        ? {
                            background: 'var(--ui-control-active-background, color-mix(in srgb, var(--accent) 16%, transparent))',
                            boxShadow: 'inset 2px 0 0 var(--theme-primary, var(--accent))'
                          }
                        : {})
                    },
                    children: [
                      jsxs('span', {
                        'data-slot': 'lane-col-name',
                        style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 },
                        children: [
                          jsx('span', {
                            'data-slot': 'lane-row-dot',
                            'aria-hidden': 'true',
                            style: {
                              width: 5,
                              height: 5,
                              borderRadius: 999,
                              flexShrink: 0,
                              marginLeft: 1,
                              marginRight: 2,
                              background: dotColor
                            }
                          }),
                          jsx('span', {
                            className: `min-w-0 truncate text-[0.8125rem] leading-[1.35] group-hover/contrib-row:text-foreground${row.needsYou > 0 || active ? ' font-semibold text-foreground' : ' text-(--ui-text-secondary)'}`,
                            children: row.title
                          }),
                          row.isCiRed
                            ? jsx('span', {
                                'data-slot': 'lane-row-ci-red',
                                title: 'Main branch CI is red',
                                style: {
                                  flexShrink: 0,
                                  padding: '0 3px',
                                  borderRadius: 3,
                                  background: 'color-mix(in srgb, #ef4444 12%, transparent)',
                                  color: '#ef4444',
                                  fontWeight: 650,
                                  fontSize: '0.56rem',
                                  lineHeight: 1.35,
                                  letterSpacing: '0.02em'
                                },
                                children: 'CI'
                              })
                            : null,
                          row.isBurstActive
                            ? jsx('span', {
                                'data-slot': 'lane-row-burst',
                                title: row.concAttr?.tooltip || (row.concAttr?.restoreCap != null && row.maxSlots != null ? `BURST ${row.concAttr.restoreCap}→${row.maxSlots}` : 'Elastic burst active'),
                                style: {
                                  flexShrink: 0,
                                  padding: '0 3px',
                                  borderRadius: 3,
                                  background: 'color-mix(in srgb, #06b6d4 10%, transparent)',
                                  color: '#06b6d4',
                                  fontWeight: 650,
                                  fontSize: '0.56rem',
                                  fontVariantNumeric: 'tabular-nums',
                                  lineHeight: 1.35
                                },
                                children: row.concAttr?.restoreCap != null && row.maxSlots != null
                                  ? `${row.concAttr.restoreCap}→${row.maxSlots}`
                                  : '↑'
                              })
                            : null,
                          row.isThrottled
                            ? jsx('span', {
                                'data-slot': 'lane-row-throttled',
                                style: {
                                  flexShrink: 0,
                                  color: '#f59e0b',
                                  opacity: 0.9,
                                  fontWeight: 600,
                                  fontSize: '0.575rem',
                                  lineHeight: 1.35
                                },
                                children: 'throt'
                              })
                            : row.isPaused
                              ? jsx('span', {
                                  'data-slot': 'lane-row-paused',
                                  style: {
                                    flexShrink: 0,
                                    color: '#f59e0b',
                                    opacity: 0.85,
                                    fontWeight: 600,
                                    fontSize: '0.58rem'
                                  },
                                  children: 'pause'
                                })
                              : null
                        ]
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-run',
                        style: row.running > 0
                          ? cellNumStyle(row.isThrottled ? '#f59e0b' : '#22c55e', 650, 1)
                          : cellNumStyle(C.muted, 400, 0.45),
                        children: String(row.running)
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-max',
                        style: row.isThrottled
                          ? cellNumStyle('#f59e0b', 700, 1)
                          : row.isBurstActive
                            ? cellNumStyle('#06b6d4', 700, 1)
                            : cellNumStyle(C.muted, 400, row.maxSlots != null ? 0.85 : 0.4),
                        children: row.maxSlots != null ? String(row.maxSlots) : '—'
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-total',
                        style: row.openTasks > 0
                          ? cellNumStyle('var(--ui-text-secondary, var(--foreground))', 500, 0.92)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: String(row.openTasks)
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-asks',
                        style: row.needsYou > 0
                          ? cellNumStyle(asksStale ? '#f59e0b' : '#ef4444', 700, asksStale ? 0.85 : 1)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: row.needsYou > 0 ? String(row.needsYou) : '—'
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-tpm',
                        style: row.tokensPerMin > 0
                          ? cellNumStyle('var(--ui-text-secondary, var(--foreground))', 400, 0.92)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: tpmCell
                      })
                    ]
                  },
                  row.lane
                )
                return mainRow
              })
            ]
          })
        : null
    ]
  })
}
