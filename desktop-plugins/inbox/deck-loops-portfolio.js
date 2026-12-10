import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  describeConcurrencyAttribution,
  isHumanConcurrencyPin,
  parseMaxCap,
  str
} from './aurora-client.js'
import { renderPortfolioProjects } from './deck-portfolio-projects.js'
import { fmtRoleMinutes, RoleMixPanel, RoleMixSparkline } from './deck-role-mix.js'
import { extractPrNum, loopToneColor } from './deck-status.js'

export function renderLoopsPortfolio({
  loops,
  loopsData,
  loopsWindow,
  setExpandedProjects,
  projectRoleMixes,
  roleMetric,
  portfolioRoleMix,
  store,
  setRoleMetric,
  unconfigured,
  loopsLoading,
  loopsError,
  renderHealthBanner,
  actionBusy,
  portfolioWorkers,
  roleMixMinimized,
  setRoleMixMinimized,
  expandedProjects,
  rolePolicyPresets
}) {
  const totalSettled = loops.reduce((s, l) => s + (Number(l.done ?? l.settled ?? 0) || 0), 0)
  const totalCards = loops.reduce((s, l) => s + Math.max(Number(l.done ?? l.settled ?? 0) || 0, Number(l.total ?? l.total_cards ?? 0) || 0), 0)
  const totalPct = totalCards > 0 ? Math.round((totalSettled / totalCards) * 100) : 0
  const totalRemaining = Math.max(0, totalCards - totalSettled)
  const lanesWithoutLoop = Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []
  const loopLaneSet = new Set(loops.map(l => str(l.lane)).filter(Boolean))
  const seenExtraAurora = new Set()
  const extraAuroraLanes = []
  for (const l of lanesWithoutLoop) {
    const ln = str(l?.lane || l?.name)
    if (!ln || loopLaneSet.has(ln) || seenExtraAurora.has(ln)) continue
    seenExtraAurora.add(ln)
    extraAuroraLanes.push(l)
  }
  const totalRunning = loops.reduce((s, l) => s + (Number(l.running ?? l.active_runs ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.running ?? l.active_runs ?? 0) || 0), 0)
  const totalMaxSlots = loops.reduce((s, l) => s + (parseMaxCap(l.max_concurrent_runs) ?? 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (parseMaxCap(l.max_concurrent_runs) ?? 0), 0)
  const totalScheduled = loops.reduce((s, l) => s + (Number(l.scheduled ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.scheduled ?? 0) || 0), 0)
  const totalBlocked = loops.reduce((s, l) => s + (Number(l.blocked ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.blocked ?? 0) || 0), 0)
  const totalClosedToday = loops.reduce((s, l) => s + (Number(l.closed_today ?? l.closedToday ?? 0) || 0), 0)
  const totalClosed72h = loops.reduce((s, l) => s + (Number(l.closed_72h ?? l.closed72h ?? 0) || 0), 0)
  const totalRollingRate = loops.reduce((s, l) => s + (Number(l.rolling_rate_per_day ?? l.rollingRatePerDay ?? 0) || 0), 0)
  const totalCbTripped = loops.reduce((s, l) => s + (Number(l.cb_tripped ?? l.cbTrippedCount ?? 0) || 0), 0)
  const totalPendingSpecs = loops.reduce((s, l) => s + (Number(l.pending_specs ?? 0) || 0), 0)
  const activeCount = loops.filter(l => (l.status || l.lane_status) === 'active').length
  const unlinkedCount = loops.filter(l => (l.status || l.lane_status) === 'missing_lane').length

  // Aggregate top transitive root blockers across all loops, sorted by blast radius
  const crossLoopBlockers = []
  const seenBlockerKeys = new Set()
  for (const loop of loops) {
    const list = Array.isArray(loop.top_blockers) ? loop.top_blockers : []
    for (const b of list) {
      if (!b || typeof b !== 'object') continue
      const bk = str(b.nodeKey ?? b.cardId ?? b.id ?? b.key ?? b.card_id)
      const dedupeKey = `${loop.lane}:${bk || str(b.title)}`
      if (seenBlockerKeys.has(dedupeKey)) continue
      seenBlockerKeys.add(dedupeKey)
      crossLoopBlockers.push({
        ...b,
        _lane: loop.lane,
        _laneTitle: str(loop.title || loop.repo_name || loop.lane),
        _key: bk,
        _unblocks: Number(b.transitiveUnblocks ?? b.fanout ?? b.downstreamCount ?? b.unblocks ?? 0) || 0
      })
    }
  }
  crossLoopBlockers.sort((a, b) => b._unblocks - a._unblocks)
  const topCrossBlockers = crossLoopBlockers.slice(0, 8)
  const totalRootBlockers = loops.reduce((s, l) => s + (Number(l.root_blockers_count ?? 0) || 0), 0)

  const activeWin = typeof loopsWindow === 'string' && loopsWindow ? loopsWindow : str(loopsData?.window || '7d')
  const factoryShare = loopsData?.factory_share && typeof loopsData.factory_share === 'object' ? loopsData.factory_share : null
  const toggleProjectExpand = lane => {
    setExpandedProjects(prev => ({ ...prev, [lane]: !prev[lane] }))
  }

  // Merge configured `loops` + `projectRoleMixes` into ONE unified deduplicated list (no duplicate listing!)
  const auroraLanesObj = loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' && !Array.isArray(loopsData.aurora_lanes)
    ? loopsData.aurora_lanes
    : {}
  const loopByLane = new Map(loops.map(l => [str(l.lane), l]))
  const projMixByLane = new Map(projectRoleMixes.map(p => [str(p.lane), p]))
  const auroraLaneByName = new Map(extraAuroraLanes.map(l => [str(l.lane || l.name), l]))
  const activeExtraLaneNames = extraAuroraLanes
    .filter(l => (Number(l.running ?? l.active_runs ?? 0) || 0) > 0
      || (Number(l.scheduled ?? 0) || 0) > 0
      || (Number(l.blocked ?? 0) || 0) > 0
      || parseMaxCap(l.max_concurrent_runs) !== null
      || Boolean(l.paused)
      || l.status === 'paused')
    .map(l => str(l.lane || l.name))
  const unifiedLanes = [...new Set([...projectRoleMixes.map(p => str(p.lane)), ...loops.map(l => str(l.lane)), ...activeExtraLaneNames].filter(Boolean))]
  const unifiedProjects = unifiedLanes.map(lane => {
    const lp = loopByLane.get(lane) || null
    const pm = projMixByLane.get(lane) || null
    const al = !lp ? (auroraLaneByName.get(lane) || (auroraLanesObj[lane] && typeof auroraLanesObj[lane] === 'object' ? auroraLanesObj[lane] : null)) : null
    const health = (lp?.health && typeof lp.health === 'object' ? lp.health : null)
      || (pm?.health && typeof pm.health === 'object' ? pm.health : null)
      || (al?.health && typeof al.health === 'object' ? al.health : null)
    const saturation = (lp?.saturation && typeof lp.saturation === 'object' ? lp.saturation : null)
      || (pm?.saturation && typeof pm.saturation === 'object' ? pm.saturation : null)
      || (al?.saturation && typeof al.saturation === 'object' ? al.saturation : null)
    const rm = pm || (lp?.role_mix && typeof lp.role_mix === 'object' ? lp.role_mix : null)
    const totals = rm?.totals || {}
    const settled = Number(lp?.done ?? lp?.settled ?? 0) || 0
    const total = Math.max(settled, Number(lp?.total ?? lp?.total_cards ?? 0) || 0)
    const pct = Number.isFinite(Number(lp?.pct ?? lp?.settled_pct))
      ? Math.round(Number(lp.pct ?? lp.settled_pct))
      : (total > 0 ? Math.round((settled / total) * 100) : 0)
    const running = Number(lp?.running ?? lp?.active_runs ?? al?.running ?? pm?.running ?? saturation?.running ?? 0) || 0
    const ready = Number(lp?.ready ?? al?.ready ?? pm?.ready ?? saturation?.ready ?? 0) || 0
    const parsedMaxR = parseMaxCap(lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? pm?.max_concurrent_runs ?? saturation?.cap)
    const hasMaxCap = parsedMaxR !== null
    const maxR = hasMaxCap ? parsedMaxR : 4
    const scheduled = Number(lp?.scheduled ?? al?.scheduled ?? pm?.scheduled ?? 0) || 0
    const blocked = Number(lp?.blocked ?? al?.blocked ?? pm?.blocked ?? 0) || 0
    const cbTripped = Number(lp?.cb_tripped ?? lp?.cbTrippedCount ?? 0) || 0
    const missingLane = Boolean(lp) && (lp.status || lp.lane_status) === 'missing_lane'
    const isPaused = Boolean(lp?.paused ?? al?.paused ?? pm?.paused) || (lp?.status || lp?.lane_status || al?.status || pm?.status) === 'paused'
    const throttleReason = str(lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? pm?.max_concurrent_runs_reason ?? '')
    const isThrottled = Boolean(lp) && !missingLane && !isPaused && (Boolean(lp.concurrency_capped) || lp.limiter?.kind === 'concurrency' || (hasMaxCap && running > maxR))
    const nextGate = lp?.next_gate && typeof lp.next_gate === 'object' ? lp.next_gate : (lp?.next_gate ? { title: str(lp.next_gate) } : null)
    const hasHumanHold = Boolean(nextGate?.hasHumanHold)
    const isIdleBlocked = !missingLane && !isPaused && running === 0 && blocked > 0
    const r4Health = str(lp?.r4_health || '')
    const r4Degraded = Number.isFinite(Number(lp?.r4_fail_timeout_ratio)) && Number(lp.r4_fail_timeout_ratio) > 0.1
    const isStuck = missingLane || isPaused || isThrottled || hasHumanHold || cbTripped > 0 || isIdleBlocked

    // Fixed traffic-light status: red (needs user attention), yellow (issues but running/fine), green (healthy/running)
    const statusBadge = isThrottled
      ? { tone: 'red', color: '#ef4444', label: 'throttled', slot: 'loop-throttled-badge', title: throttleReason || 'Concurrency throttled — needs attention' }
      : hasHumanHold
        ? { tone: 'red', color: '#ef4444', label: 'HOLD', slot: 'loop-stuck-badge', title: nextGate?.title ? `Human hold: ${str(nextGate.title)}` : 'Human hold — needs your attention' }
        : missingLane
          ? { tone: 'yellow', color: '#f59e0b', label: 'no lane', slot: 'missing-lane-badge', title: 'No Aurora lane registered' }
          : isPaused
            ? { tone: 'yellow', color: '#f59e0b', label: 'paused', slot: 'loop-stuck-badge', title: 'Lane is paused' }
            : cbTripped > 0
              ? { tone: 'yellow', color: '#f59e0b', label: `${cbTripped} CB`, slot: 'loop-stuck-badge', title: `${cbTripped} circuit breaker${cbTripped === 1 ? '' : 's'} tripped` }
              : isIdleBlocked
                ? { tone: 'yellow', color: '#f59e0b', label: 'blocked', slot: 'loop-stuck-badge', title: `${blocked} blocked, 0 running` }
                : r4Degraded
                  ? { tone: 'yellow', color: '#f59e0b', label: r4Health || 'degraded', slot: 'project-status-badge', title: `${r4Health || 'R4 degraded'} — elevated failure/timeout ratio` }
                  : !lp
                    ? { tone: 'green', color: '#22c55e', label: running > 0 ? 'running' : 'lane', slot: 'project-lane-badge', title: running > 0 ? (hasMaxCap ? `Aurora lane · ${running}/${maxR} running` : `Aurora lane · ${running} running`) : 'Aurora-only lane' }
                    : running > 0
                      ? { tone: 'green', color: '#22c55e', label: 'running', slot: 'project-status-badge', title: r4Health ? `${r4Health} · ${hasMaxCap ? `${running}/${maxR}` : running} active` : `${hasMaxCap ? `${running}/${maxR}` : running} active` }
                      : total > 0 && settled >= total
                        ? { tone: 'green', color: '#22c55e', label: 'done', slot: 'project-status-badge', title: `${settled}/${total} settled` }
                        : { tone: 'green', color: '#22c55e', label: 'active', slot: 'project-status-badge', title: r4Health || 'Healthy loop' }

    const metricVal = roleMetric === 'tokens'
      ? (Number(totals.tokens ?? 0) || 0)
      : roleMetric === 'cost'
        ? (Number(totals.cost_usd ?? 0) || 0)
        : (Number(totals.active_minutes ?? 0) || 0)
    const pinMaxRuns = pm?.max_concurrent_runs ?? lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? null
    const pinSetBy = pm?.max_concurrent_runs_set_by ?? lp?.max_concurrent_runs_set_by ?? al?.max_concurrent_runs_set_by ?? null
    const pinReason = pm?.max_concurrent_runs_reason ?? lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? null
    const pinExpiresAt = pm?.max_concurrent_runs_expires_at ?? lp?.max_concurrent_runs_expires_at ?? al?.max_concurrent_runs_expires_at ?? null
    const hasHumanPin = isHumanConcurrencyPin({
      max_concurrent_runs: pinMaxRuns,
      max_concurrent_runs_set_by: pinSetBy,
      max_concurrent_runs_reason: pinReason,
      max_concurrent_runs_expires_at: pinExpiresAt
    })
    const concAttr = describeConcurrencyAttribution({
      max_concurrent_runs: pinMaxRuns ?? (hasMaxCap ? maxR : null),
      max_concurrent_runs_set_by: pinSetBy,
      max_concurrent_runs_reason: pinReason,
      max_concurrent_runs_expires_at: pinExpiresAt
    }, saturation)
    return {
      lane,
      title: str(lp?.title || lp?.repo_name || pm?.title || al?.title || lane),
      hasLoop: Boolean(lp),
      loop: lp,
      auroraLane: al,
      projMix: pm,
      roleMix: rm,
      health,
      saturation,
      concAttr,
      totals,
      settled,
      total,
      pct,
      running,
      ready,
      hasMaxCap,
      maxR,
      scheduled,
      blocked,
      cbTripped,
      missingLane,
      isPaused,
      throttleReason,
      isThrottled,
      nextGate,
      hasHumanHold,
      isIdleBlocked,
      isStuck,
      statusBadge,
      metricVal,
      pinMaxRuns,
      pinSetBy,
      pinReason,
      pinExpiresAt,
      hasHumanPin
    }
  })
  unifiedProjects.sort((a, b) => {
    if (b.metricVal !== a.metricVal) return b.metricVal - a.metricVal
    if (a.hasLoop !== b.hasLoop) return a.hasLoop ? -1 : 1
    return (Number(b.totals?.runs) || 0) - (Number(a.totals?.runs) || 0) || a.lane.localeCompare(b.lane)
  })
  const stuckProjectsCount = unifiedProjects.filter(p => p.isStuck).length
  const fleetSaturation = loopsData?.fleet_saturation && typeof loopsData.fleet_saturation === 'object' ? loopsData.fleet_saturation : null
  const fleetSatTotalCap = Number(fleetSaturation?.total_cap ?? 0) || 0
  const fleetSatActiveRuns = Number(fleetSaturation?.active_runs ?? 0) || 0
  const fleetSatUtilPct = fleetSatTotalCap > 0
    ? (Number.isFinite(Number(fleetSaturation?.utilization_pct)) && fleetSaturation?.utilization_pct !== null
        ? Number(fleetSaturation.utilization_pct)
        : Math.round((fleetSatActiveRuns / fleetSatTotalCap) * 1000) / 10)
    : null
  const fleetSatColor = fleetSatUtilPct === null
    ? C.muted
    : (fleetSatUtilPct < 50 ? '#f59e0b' : (fleetSatUtilPct <= 85 ? '#22c55e' : '#3b82f6'))
  const fleetSatTone = fleetSatUtilPct === null
    ? 'muted'
    : (fleetSatUtilPct < 50 ? 'amber' : (fleetSatUtilPct <= 85 ? 'green' : 'blue'))
  const fleetSatStarved = Array.isArray(fleetSaturation?.starved_lanes) ? fleetSaturation.starved_lanes.filter(Boolean) : []
  const fleetSatThrottled = Array.isArray(fleetSaturation?.throttled_lanes) ? fleetSaturation.throttled_lanes.filter(Boolean) : []
  const portfolioMixTotals = portfolioRoleMix?.totals || null
  const portfolioMixSeries = Array.isArray(portfolioRoleMix?.series) && portfolioRoleMix.series.length >= 2 ? portfolioRoleMix.series : []

  return jsxs('div', {
    'data-slot': 'loops-page',
    'data-mode': 'portfolio',
    style: { display: 'flex', flexDirection: 'column', gap: 12, padding: '16px 22px 32px', height: '100%', overflow: 'auto' },
    children: [
      // Header bar: Title + Timescale (1h | 1d | 7d | 30d) + Metric (Time | Tokens | Cost) + Add Repo + Refresh
      renderPortfolioHeader({
        stuckProjectsCount,
        unlinkedCount,
        activeCount,
        loops,
        activeWin,
        store,
        roleMetric,
        setRoleMetric,
        unconfigured,
        loopsLoading
      }),
      loopsError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: loopsError }) : null,

      // System Health / Stall Alert Banner (defaults to 1-line summary; click to expand/collapse)
      renderHealthBanner(),

      // Compact Fleet Saturation Gauge Bar
      fleetSatTotalCap > 0
        ? renderFleetSaturation({
          fleetSatTone,
          fleetSatActiveRuns,
          fleetSatTotalCap,
          fleetSatUtilPct,
          fleetSatColor,
          fleetSatThrottled,
          fleetSatStarved,
          actionBusy,
          store
        })
        : null,

      // Portfolio KPI Summary Strip
      loops.length > 0
        ? renderPortfolioKpis({
          totalSettled,
          totalCards,
          totalPct,
          totalRunning,
          totalRemaining,
          loops,
          totalMaxSlots,
          totalScheduled,
          totalBlocked,
          activeWin,
          portfolioMixSeries,
          roleMetric,
          portfolioMixTotals,
          totalClosedToday,
          totalClosed72h,
          totalRollingRate,
          totalCbTripped,
          totalRootBlockers,
          totalPendingSpecs,
          factoryShare
        })
        : null,

      // Shared Worker Fleet Strip
      portfolioWorkers.length > 0
        ? jsxs('div', {
            'data-slot': 'portfolio-worker-fleet',
            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.7rem', color: C.muted },
            children: [
              jsx('span', { style: { fontWeight: 650, textTransform: 'uppercase', fontSize: '0.65rem', marginRight: 2 }, children: 'Fleet:' }),
              ...portfolioWorkers.map((w, idx) =>
                jsx('span', {
                  style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, fontVariantNumeric: 'tabular-nums' },
                  children: `${str(w.name || w.id)} ${Number(w.active ?? w.busy ?? 0)}/${Number(w.max ?? w.capacity ?? w.slots ?? 0)}`
                }, idx)
              )
            ]
          })
        : null,

      // Minimizable Global Work Mix by Role (defaults to 1-line summary; click to expand full table)
      portfolioRoleMix
        ? jsx(RoleMixPanel, {
            roleMix: portfolioRoleMix,
            metric: roleMetric,
            onMetricChange: setRoleMetric,
            title: `Work Mix (${activeWin})`,
            windowLabel: activeWin,
            minimized: roleMixMinimized,
            onToggleMinimized: () => setRoleMixMinimized(v => !v)
          })
        : null,

      // Unified Project Rows Table (every project/lane listed ONCE; click row to expand inline)
      renderPortfolioProjects({
        unifiedProjects,
        activeWin,
        actionBusy,
        expandedProjects,
        roleMetric,
        toggleProjectExpand,
        store,
        loopsData,
        rolePolicyPresets
      }),

      // Cross-Loop Top Transitive Root Blockers
      topCrossBlockers.length > 0
        ? renderPortfolioBlockers({ topCrossBlockers, store })
        : null
    ]
  })
}

function renderPortfolioHeader({
  stuckProjectsCount,
  unlinkedCount,
  activeCount,
  loops,
  activeWin,
  store,
  roleMetric,
  setRoleMetric,
  unconfigured,
  loopsLoading
}) {
  return jsxs('div', {
    style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
    children: [
      jsx('h1', { style: { margin: 0, fontSize: '1.05rem', fontWeight: 700 }, children: 'Repo & Campaign Loops' }),
      jsx('span', {
        style: { fontSize: '0.75rem', color: stuckProjectsCount > 0 ? '#f59e0b' : C.muted, fontVariantNumeric: 'tabular-nums', fontWeight: stuckProjectsCount > 0 ? 600 : 400 },
        children: [
          unlinkedCount > 0 ? `${activeCount} active · ${unlinkedCount} unlinked` : `${loops.length} active`,
          stuckProjectsCount > 0 ? ` · ${stuckProjectsCount} need attention` : ''
        ].join('')
      }),
      jsxs('div', {
        'data-slot': 'loops-window-switcher',
        role: 'group',
        'aria-label': 'Time window',
        style: { display: 'inline-flex', gap: 3, marginLeft: 4 },
        children: ['1h', '1d', '7d', '30d'].map(w =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-loop-window': w,
            'aria-pressed': activeWin === w ? 'true' : 'false',
            style: { height: 22, padding: '0 7px', fontSize: '0.7rem', ...(activeWin === w ? ACCENT : {}) },
            onClick: () => void store.setLoopsWindow?.(w),
            children: w
          }, w)
        )
      }),
      jsxs('div', {
        'data-slot': 'loops-metric-switcher',
        role: 'group',
        'aria-label': 'Work mix metric',
        style: { display: 'inline-flex', gap: 3 },
        children: [
          { id: 'time', label: 'Time' },
          { id: 'tokens', label: 'Tokens' },
          { id: 'cost', label: 'Cost' }
        ].map(opt =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-portfolio-metric': opt.id,
            'aria-pressed': roleMetric === opt.id ? 'true' : 'false',
            style: { height: 22, padding: '0 7px', fontSize: '0.7rem', ...(roleMetric === opt.id ? ACCENT : {}) },
            onClick: () => setRoleMetric(opt.id),
            children: opt.label
          }, opt.id)
        )
      }),
      jsxs('div', {
        style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 8 },
        children: [
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'open-add-repo',
            title: unconfigured.length > 0 ? `Configure a repo loop (${unconfigured.length} unconfigured repos)` : 'Configure a repo loop',
            onClick: () => store.openLoopSetup?.(''),
            children: '+ Add Repo'
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'refresh-loops',
            onClick: () => void store.fetchLoops?.({ window: activeWin, force: true }),
            children: loopsLoading ? 'Refreshing…' : '↻ Refresh'
          })
        ]
      })
    ]
  })
}

function renderFleetSaturation({
  fleetSatTone,
  fleetSatActiveRuns,
  fleetSatTotalCap,
  fleetSatUtilPct,
  fleetSatColor,
  fleetSatThrottled,
  fleetSatStarved,
  actionBusy,
  store
}) {
  return jsxs('div', {
    'data-slot': 'fleet-saturation-bar',
    'data-tone': fleetSatTone,
    style: {
      display: 'flex',
      alignItems: 'center',
      gap: 10,
      flexWrap: 'wrap',
      padding: '7px 12px',
      borderRadius: 10,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
      fontSize: '0.74rem'
    },
    children: [
      jsx('span', {
        'data-slot': 'fleet-saturation-label',
        style: { fontWeight: 650, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' },
        children: `Fleet Saturation: ${fleetSatActiveRuns} / ${fleetSatTotalCap} (${fleetSatUtilPct}%)`
      }),
      jsx('div', {
        'data-slot': 'fleet-saturation-track',
        style: {
          flex: 1,
          minWidth: 110,
          height: 6,
          borderRadius: 999,
          background: 'color-mix(in srgb, var(--foreground) 10%, transparent)',
          overflow: 'hidden'
        },
        children: jsx('div', {
          'data-slot': 'fleet-saturation-fill',
          style: {
            width: `${Math.max(0, Math.min(100, Number(fleetSatUtilPct) || 0))}%`,
            height: '100%',
            borderRadius: 999,
            background: fleetSatColor
          }
        })
      }),
      fleetSatThrottled.length > 0
        ? jsx('span', {
            'data-slot': 'fleet-saturation-throttled-badge',
            title: `Red-main throttled lanes: ${fleetSatThrottled.join(', ')}`,
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              padding: '1px 7px',
              borderRadius: 999,
              border: '1px solid color-mix(in srgb, #ef4444 55%, transparent)',
              background: 'color-mix(in srgb, #ef4444 12%, transparent)',
              color: '#ef4444',
              fontSize: '0.66rem',
              fontWeight: 700,
              fontVariantNumeric: 'tabular-nums',
              whiteSpace: 'nowrap'
            },
            children: `${fleetSatThrottled.length} red-main`
          })
        : null,
      fleetSatStarved.length > 0
        ? jsx('button', {
            type: 'button',
            className: BTN,
            'data-slot': 'fleet-saturate-btn',
            'data-action': 'saturate-fleet',
            title: `Refill lanes below activity floor via repopt saturate (${fleetSatStarved.join(', ')})`,
            disabled: Boolean(actionBusy),
            onClick: () => void store.saturateLoops?.(),
            style: {
              height: 22,
              padding: '0 9px',
              fontSize: '0.68rem',
              fontWeight: 700,
              whiteSpace: 'nowrap',
              ...ACCENT
            },
            children: actionBusy === 'saturate:all' ? 'Saturating…' : 'Saturate'
          })
        : null
    ]
  })
}

function renderPortfolioKpis({
  totalSettled,
  totalCards,
  totalPct,
  totalRunning,
  totalRemaining,
  loops,
  totalMaxSlots,
  totalScheduled,
  totalBlocked,
  activeWin,
  portfolioMixSeries,
  roleMetric,
  portfolioMixTotals,
  totalClosedToday,
  totalClosed72h,
  totalRollingRate,
  totalCbTripped,
  totalRootBlockers,
  totalPendingSpecs,
  factoryShare
}) {
  return jsxs('div', {
    'data-slot': 'loops-portfolio-kpis',
    style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10 },
    children: [
      jsxs('div', {
        'data-slot': 'portfolio-kpi-progress',
        style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
        children: [
          jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Total Progress' }),
          jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${totalSettled}/${totalCards} (${totalPct}%)` }),
          jsxs('div', {
            style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
            children: [
              jsx('div', { style: { width: `${totalCards ? (totalSettled / totalCards) * 100 : 0}%`, background: '#22c55e' } }),
              jsx('div', { style: { width: `${totalCards ? (totalRunning / totalCards) * 100 : 0}%`, background: '#3b82f6' } })
            ]
          }),
          jsx('div', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${totalRemaining} remaining across ${loops.length} loops` })
        ]
      }),
      jsxs('div', {
        'data-slot': 'portfolio-kpi-execution',
        style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
        children: [
          jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Live Execution' }),
          jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: totalRunning > 0 ? '#22c55e' : 'inherit' }, children: totalMaxSlots > 0 ? `${totalRunning}/${totalMaxSlots} active` : `${totalRunning} active` }),
          jsx('div', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${totalScheduled} scheduled · ${totalBlocked} blocked` })
        ]
      }),
      jsxs('div', {
        'data-slot': 'portfolio-kpi-throughput',
        'data-window': activeWin,
        style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
            children: [
              jsx('span', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: `Throughput (${activeWin})` }),
              portfolioMixSeries.length >= 2
                ? jsx(RoleMixSparkline, { series: portfolioMixSeries, metric: roleMetric, color: '#3b82f6', width: 64, height: 16 })
                : null
            ]
          }),
          jsx('div', {
            style: { fontSize: '1.05rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
            children: portfolioMixTotals
              ? `${Number(portfolioMixTotals.runs) || 0} runs · ${fmtRoleMinutes(portfolioMixTotals.active_minutes)}`
              : `+${totalClosedToday} today`
          }),
          jsx('div', {
            style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
            children: portfolioMixTotals
              ? `+${totalClosedToday} today · +${totalClosed72h} / 72h${totalRollingRate > 0 ? ` · ${Math.round(totalRollingRate)}/d` : ''}`
              : (totalRollingRate > 0 ? `+${totalClosed72h} / 72h · ${Math.round(totalRollingRate)}/d rolling` : `+${totalClosed72h} / 72h`)
          })
        ]
      }),
      jsxs('div', {
        'data-slot': 'portfolio-kpi-health',
        style: { padding: 12, borderRadius: 10, border: `1px solid ${totalCbTripped > 0 ? 'color-mix(in srgb, #f59e0b 40%, var(--border))' : C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
        children: [
          jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Blockers & Health' }),
          jsx('div', {
            style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: totalCbTripped > 0 ? '#f59e0b' : '#22c55e' },
            children: totalCbTripped > 0 ? `${totalCbTripped} CB tripped` : '0 CB tripped'
          }),
          jsx('div', {
            style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
            children: `${totalRootBlockers} root blockers${totalPendingSpecs > 0 ? ` · ${totalPendingSpecs} pending specs` : ''}`
          })
        ]
      }),
      factoryShare
        ? jsxs('div', {
            'data-slot': 'portfolio-kpi-factory-share',
            'data-window': activeWin,
            title: `Hermes (factory): ${fmtRoleMinutes(factoryShare.hermes_minutes)} (${factoryShare.hermes_pct}%) · Product: ${fmtRoleMinutes(factoryShare.product_minutes)} (${factoryShare.product_pct}%)${factoryShare.default_pct > 0 ? ` · Default/unclassified: ${fmtRoleMinutes(factoryShare.default_minutes)} (${factoryShare.default_pct}%)` : ''}`,
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
            children: [
              jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: `Hermes Share (${activeWin})` }),
              jsxs('div', {
                style: { display: 'flex', alignItems: 'baseline', gap: 6, fontSize: '1.05rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                children: [
                  jsx('span', { style: { color: factoryShare.hermes_pct > 40 ? '#f59e0b' : '#22c55e' }, children: `${factoryShare.hermes_pct}%` }),
                  jsx('span', { style: { fontSize: '0.72rem', fontWeight: 500, color: C.muted }, children: `Hermes · ${factoryShare.product_pct}% Product` })
                ]
              }),
              jsxs('div', {
                style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
                children: [
                  jsx('div', { style: { width: `${factoryShare.product_pct}%`, background: '#22c55e' } }),
                  jsx('div', { style: { width: `${factoryShare.hermes_pct}%`, background: '#f59e0b' } }),
                  factoryShare.default_pct > 0
                    ? jsx('div', { style: { width: `${factoryShare.default_pct}%`, background: '#94a3b8' } })
                    : null
                ]
              }),
              jsx('div', {
                style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: `${fmtRoleMinutes(factoryShare.hermes_minutes)} Hermes · ${fmtRoleMinutes(factoryShare.product_minutes)} Product${factoryShare.default_pct > 0 ? ` · ${factoryShare.default_pct}% default` : ''}`
              })
            ]
          })
        : null
    ]
  })
}

function renderPortfolioBlockers({ topCrossBlockers, store }) {
  return jsxs('div', {
    'data-slot': 'loops-portfolio-blockers',
    style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
        children: [
          jsx('strong', { style: { fontSize: '0.82rem' }, children: 'Top Root Blockers Across All Loops' }),
          jsx('span', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `Top ${topCrossBlockers.length} by downstream fan-out — click to open DAG` })
        ]
      }),
      jsx('div', {
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 8 },
        children: topCrossBlockers.map((b, idx) => {
          const bSt = str(b.st ?? b.status ?? 'todo').toLowerCase()
          const bHold = Boolean(b.hold ?? b.hasHumanHold)
          const bPr = extractPrNum(b)
          let badgeLabel = bSt
          let badgeColor = loopToneColor(bSt)
          if (bHold) {
            badgeColor = '#ef4444'
            badgeLabel = typeof b.hold === 'string' && b.hold ? `${bSt} · ${b.hold}` : `${bSt} · HOLD`
          } else if (bSt === 'scheduled' && b.wait?.kind) {
            badgeLabel = b.wait.kind === 'merge_queue' ? 'MQ' : str(b.wait.kind)
          }
          return jsxs('button', {
            type: 'button',
            'data-slot': 'portfolio-blocker-row',
            'data-lane': b._lane,
            onClick: () => store.openLoopDetail?.(b._lane, 'dag', { dagKey: b._key || null }),
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 7,
              padding: '7px 10px',
              borderRadius: 8,
              border: `1px solid ${bHold ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
              background: 'transparent',
              color: 'inherit',
              cursor: 'pointer',
              textAlign: 'left',
              fontSize: '0.75rem',
              minWidth: 0
            },
            children: [
              jsx('span', { style: { padding: '1px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 8%, transparent)', fontSize: '0.66rem', fontWeight: 650, flexShrink: 0 }, children: b._laneTitle }),
              jsx('span', { style: { padding: '1px 6px', borderRadius: 5, border: `1px solid ${C.border}`, fontWeight: 700, fontSize: '0.66rem', color: b._unblocks >= 5 ? '#f59e0b' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums', flexShrink: 0 }, children: `Unblocks ${b._unblocks}` }),
              jsx('span', { style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${badgeColor}`, color: badgeColor, fontSize: '0.63rem', fontWeight: 650, flexShrink: 0 }, children: badgeLabel }),
              bPr ? jsx('span', { style: { fontSize: '0.67rem', color: C.accent, flexShrink: 0 }, children: `#${bPr}` }) : null,
              jsx('span', { style: { fontWeight: 550, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(b.title || b._key) })
            ]
          }, `${b._lane}-${b._key || idx}`)
        })
      })
    ]
  })
}
