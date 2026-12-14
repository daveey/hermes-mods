import { useValue } from '@hermes/plugin-sdk'
import { beginLaneTiming, cancelLaneTiming, finishLaneTiming, startPanelTiming } from './client-panel-rum.js'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  BTN,
  buildSidebarLaneRows,
  C,
  describeConcurrencyAttribution,
  EMPTY_LOOPS_ATOM,
  FALLBACK_BOOL_ATOM,
  firstLine,
  fmtLaneTokensPerMin,
  isLaneMainCiRed,
  normalizeLaneDeckSections,
  normalizeLoopSpecs,
  str
} from './aurora-client.js'
import { buildDagCardMap, resolveDagNodeStatus } from './deck-dag.js'
import { summarizeLaneGuardian } from './deck-guardian.js'
import { renderPendingIdeas, renderWaitingAsks } from './deck-lane-asks.js'
import { renderCircuitBreakers, renderMainIncident, resolveLaneMainIncident } from './deck-lane-health.js'
import { renderLaneHud, renderThrottleDrawer } from './deck-lane-hud.js'
import {
  buildLaneInFlightRows,
  buildLaneMilestoneRows,
  fmtRelShort,
  isLoopCardActivelyRunning
} from './deck-lane-progress-model.js'
import {
  renderLaneBurndown,
  renderLaneDag,
  renderLaneInFlight,
  renderLaneMilestones
} from './deck-lane-progress.js'
import { renderLaneOperations, renderMetaOperations } from './deck-lane-roles.js'
import { fmtDeckEta, renderDeckSummaryParts } from './deck-lane-section.js'
import { policyControls, useLanePolicy } from './deck-role-policy.js'
import { CANONICAL_DECK_ROLES } from './deck-role-log.js'

export function LaneDeckRightPane({ store }) {
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const loopsGateway = useValue(store.$loopsGateway || FALLBACK_BOOL_ATOM)
  const attention = useValue(store.$attention) || []
  const asksHealthy = useValue(store.$asksHealthy || FALLBACK_BOOL_ATOM)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const asksStale = Boolean(asksMeta && asksMeta.stale)
  const selectedLaneRaw = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  const deckMode = useValue(store.$laneDeckMode || FALLBACK_BOOL_ATOM) || 'detail'
  const deckSections = normalizeLaneDeckSections(useValue(store.$laneDeckSections || FALLBACK_BOOL_ATOM))
  const toggleSection = id => () => store.toggleLaneDeckSection?.(id)
  const throttleOpen = Boolean(useValue(store.$throttleDrawerOpen || FALLBACK_BOOL_ATOM))
  const waitingScope = useValue(store.$laneDeckWaitingScope || FALLBACK_BOOL_ATOM) || 'lane'
  const viewsByLane = useValue(store.$loopViewByLane || FALLBACK_BOOL_ATOM) || {}
  const loopViewErrorByLane = useValue(store.$loopViewErrorByLane || FALLBACK_BOOL_ATOM) || {}
  const loopViewLoading = Boolean(useValue(store.$loopViewLoading || FALLBACK_BOOL_ATOM))
  const actionBusy = useValue(store.$loopActionBusy || FALLBACK_BOOL_ATOM) || ''
  const decidedSpecs = useValue(store.$decidedSpecFiles || FALLBACK_BOOL_ATOM) || {}
  const expandedIdeas = useValue(store.$expandedIdeaDetails || FALLBACK_BOOL_ATOM) || {}
  const expandedMilestones = useValue(store.$expandedLaneMilestones || FALLBACK_BOOL_ATOM) || {}
  const unstackedCompletedMilestones = useValue(store.$unstackedCompletedMilestones || FALLBACK_BOOL_ATOM) || {}
  const unstackedMilestoneDoneCards = useValue(store.$unstackedMilestoneDoneCards || FALLBACK_BOOL_ATOM) || {}
  const roleInspector = useValue(store.$roleLogInspector || FALLBACK_BOOL_ATOM)
  const localThrottleOv = useValue(store.$localThrottleOverrides || FALLBACK_BOOL_ATOM) || {}

  // Start before portfolio data resolves; consume only for the initial detail hydration.
  const [initialTiming] = useState(() => ({ finish: startPanelTiming('lane_deck_load') }))
  const [policyTtls, setPolicyTtls] = useState({})
  const [quickIdeaOpen, setQuickIdeaOpen] = useState(false)
  const [quickIdeaText, setQuickIdeaText] = useState('')

  const rows = buildSidebarLaneRows({
    loopsData,
    loopsGateway: typeof loopsGateway === 'string' ? loopsGateway : '',
    attention,
    asksHealthy,
    matchLoopForEntry: store.matchLoopForEntry
  })

  const laneKey = str(typeof selectedLaneRaw === 'string' && selectedLaneRaw ? selectedLaneRaw : rows[0]?.lane || '').trim()
  const policy = policyControls(useLanePolicy(store, deckMode === 'portfolio' || !deckSections.ops ? '' : laneKey))
  const row = rows.find(r => r.lane === laneKey) || rows[0] || null
  const loopsList = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const loop = loopsList.find(l => str(l?.lane) === laneKey) || null
  const selectedGateway = store.selectedLoopsGateway?.() ?? loopsGateway
  const view = (laneKey && viewsByLane?.[laneKey]) || null

  useEffect(() => {
    setQuickIdeaOpen(false)
    if (laneKey) {
      void store.fetchLoopView?.(laneKey, { silent: true, compact: true, coalesce: true })
    }
  }, [laneKey, selectedGateway])

  useEffect(() => {
    if (!laneKey || deckMode === 'portfolio' || !row) return
    const key = store.$selectedLoopLane || store
    const pending = beginLaneTiming(key, laneKey, selectedGateway, false, initialTiming.finish)
    initialTiming.finish = null
    return () => cancelLaneTiming(key, pending)
  }, [store, laneKey, selectedGateway, deckMode, Boolean(row)])
  useEffect(() => {
    if (!laneKey || deckMode === 'portfolio' || !row) return
    const key = store.$selectedLoopLane || store
    finishLaneTiming(key, beginLaneTiming(key, laneKey, selectedGateway), view)
  })

  // Portfolio ("All Lanes") mode inside the Right Column
  if (deckMode === 'portfolio' || !row) {
    return renderLaneFleet({ rows, store })
  }

  // Resolve lane vitals, throttle/CI state, waiting items, roles, meta-ops, and active/upcoming tasks
  const throtOv = localThrottleOv[laneKey] || null
  const effectiveCap = throtOv && throtOv.cap !== undefined ? throtOv.cap : row.maxSlots
  const concAttr = row.concAttr || describeConcurrencyAttribution(loop || {})
  const detailHasLifecycle = view?.gateway === selectedGateway && typeof view?.lane_summary?.paused === 'boolean'
  const listOwnsLane = loopsData?.gateway === selectedGateway && row.lane === laneKey
  const listHasLifecycle = listOwnsLane && Number.isSafeInteger(row.pauseEpoch)
  const viewHasLifecycle = detailHasLifecycle && (!listHasLifecycle ||
    view.lane_summary.pause_epoch > row.pauseEpoch ||
    (view.lane_summary.pause_epoch === row.pauseEpoch && view.lane_summary.paused === false))
  const effectivePaused = viewHasLifecycle ? view.lane_summary.paused : listOwnsLane && row.isPaused
  const pauseEpoch = viewHasLifecycle ? view.lane_summary.pause_epoch : listOwnsLane ? row.pauseEpoch : undefined
  const lifecycleReady = viewHasLifecycle || (listOwnsLane && Number.isSafeInteger(row.pauseEpoch))
  const renderedGateway = listOwnsLane ? selectedGateway : null
  const wm = loop?.health?.watch_main || view?.loop?.health?.watch_main || null
  const isCiRed = isLaneMainCiRed({ watchMain: wm, concAttr })
  const inCiMq = Number(loop?.in_ci_mq ?? view?.telemetry?.metrics?.inCiMq ?? 0) || 0
  const settled = Number(loop?.settled ?? view?.loop?.settled ?? 0) || 0
  const totalCards = Number(loop?.total ?? view?.loop?.total ?? 0) || 0
  const settledPct = totalCards > 0 ? Math.round((settled / totalCards) * 100) : 0
  const liveTpm = Number(view?.lane_summary?.live_tokens_per_min ?? loop?.live_tokens_per_min ?? row.tokensPerMin ?? 0) || 0

  const statusBadge = effectivePaused
    ? { label: 'PAUSED', color: '#f59e0b' }
    : isCiRed
      ? { label: 'CI RED', color: '#ef4444' }
      : row.isThrottled
        ? { label: 'THROTTLED', color: '#f59e0b' }
        : row.running > 0
          ? { label: 'RUNNING', color: '#22c55e' }
          : { label: 'IDLE', color: C.muted }

  // Waiting on You items (strictly blocking cards preventing work; pending idea approvals live in their own section)
  const allBlockingAsks = attention.filter(e => e && !e.resolvedByAgent && e.kind !== 'idea_approval' && e.raw?.kind !== 'idea_approval')
  const allLanesAskCount = allBlockingAsks.length
  const laneAttentionAsks = waitingScope === 'all'
    ? allBlockingAsks
    : allBlockingAsks.filter(e => {
        const m = store.matchLoopForEntry?.(e)
        const raw = e.raw || {}
        return str(m?.lane || raw.lane || raw.context?.lane || '').trim().toLowerCase() === laneKey.toLowerCase()
      })
  const rawPendingIdeas = (
    Array.isArray(view?.pending_idea_approvals) && view.pending_idea_approvals.length > 0
      ? view.pending_idea_approvals
      : normalizeLoopSpecs(view).filter(s => str(s.stage).toLowerCase() === 'proposed')
  ).filter(sp => {
    const ref = str(sp?.file || sp?.path || sp?.spec_file || sp?.basename || sp?.id || '').trim().replace(/^\/+/, '')
    const base = ref.split('/').pop()
    return !decidedSpecs[`${laneKey}:${ref}`] && !decidedSpecs[`${laneKey}:${base}`]
  })
  const waitingTotal = laneAttentionAsks.length

  // Guardian & Active Meta-Operations (Accelerate Graph & Retro)
  const guardianSummary = summarizeLaneGuardian(view || loop || {})
  const guardianState = (view?.guardian?.guardian_state || view?.lane_summary?.guardian_state || loop?.guardian_state || {})
  const activeMetaList = Array.isArray(guardianState.active_meta_ops) ? guardianState.active_meta_ops : []
  const roleTimeline = Array.isArray(view?.role_timeline)
    ? view.role_timeline
    : (Array.isArray(view?.telemetry?.role_timeline) ? view.telemetry.role_timeline : [])
  const roleRowByKey = Object.fromEntries(roleTimeline.filter(r => r && r.role).map(r => [str(r.role), r]))

  const accelMeta = activeMetaList.find(m => /accel/i.test(str(m?.role || m?.kind))) || null
  const retroMeta = activeMetaList.find(m => /retro/i.test(str(m?.role || m?.kind))) || null
  const accelTl = roleRowByKey.accelerate || null
  const retroTl = roleRowByKey.retro_probes || roleRowByKey.retro || null
  const accelLastNum = accelMeta?.numerical_summary
    || [...(Array.isArray(accelTl?.ticks_12h) ? accelTl.ticks_12h : [])].reverse().find(t => t?.numerical_summary)?.numerical_summary
    || null
  const retroLastNum = retroMeta?.numerical_summary
    || [...(Array.isArray(retroTl?.ticks_12h) ? retroTl.ticks_12h : [])].reverse().find(t => t?.numerical_summary)?.numerical_summary
    || null
  const isAccelRunning = Boolean(
    guardianSummary.status === 'accelerating'
    || guardianSummary.activeAccelerateCardId
    || (Number(accelTl?.active_count) || 0) > 0
    || str(accelMeta?.status).toLowerCase() === 'running'
  )
  const isRetroRunning = Boolean(
    guardianSummary.status === 'retro_running'
    || guardianSummary.activeRetroCardId
    || (Number(retroTl?.active_count) || 0) > 0
    || str(retroMeta?.status).toLowerCase() === 'running'
  )

  // Working On Now & Working On Soon
  const activeNowCards = (Array.isArray(view?.active) ? view.active : []).filter(c => isLoopCardActivelyRunning(c))
  const workingSoonCards = Array.isArray(view?.working_soon) && view.working_soon.length > 0
    ? view.working_soon
    : (Array.isArray(view?.telemetry?.working_soon) ? view.telemetry.working_soon : [])
  const mainIncident = resolveLaneMainIncident({
    view,
    loop,
    wm,
    concAttr,
    isCiRed,
    effectiveCap
  })

  const burnSeries = Array.isArray(view?.telemetry?.burnSeries)
    ? view.telemetry.burnSeries
    : (Array.isArray(loop?.burn_series) ? loop.burn_series : [])

  // One-line summaries for the collapsed Lane Deck sections (colored to match expanded sections)
  const accelGates = accelLastNum?.gates_boosted ?? accelLastNum?.priority_boosts ?? guardianSummary.suggestions.filter(sg => sg.kind === 'root_blocker').length
  const accelDrag = accelLastNum?.edges_cut ?? guardianSummary.anomalyCount
  const retroReady = guardianSummary.retroCommitThreshold > 0 && guardianSummary.retroCommits >= guardianSummary.retroCommitThreshold
  const metaSummary = renderDeckSummaryParts([
    { key: 'accel', text: isAccelRunning ? 'Accelerate RUNNING' : `Accelerate ${accelTl?.last_run_at ? fmtRelShort(accelTl.last_run_at) : 'idle'}`, color: isAccelRunning ? '#3b82f6' : null, bold: isAccelRunning },
    { key: 'boosted', text: `${accelGates} boosted`, color: Number(accelGates) > 0 ? '#3b82f6' : null, bold: Number(accelGates) > 0 },
    { key: 'drag', text: `${accelDrag} drag`, color: Number(accelDrag) > 0 ? '#f59e0b' : null, bold: Number(accelDrag) > 0 },
    { key: 'retro', text: isRetroRunning ? 'Retro RUNNING' : `Retro ${guardianSummary.retroCommits}/${guardianSummary.retroCommitThreshold} commits`, color: isRetroRunning || retroReady ? '#ec4899' : null, bold: isRetroRunning }
  ])
  const ideasSummary = renderDeckSummaryParts([
    { key: 'ideas', text: `${rawPendingIdeas.length} pending`, color: '#a855f7', bold: true }
  ])
  const burnEta = fmtDeckEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
  const burnClosedToday = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
  const burnRemaining = Math.max(0, totalCards - settled)
  const burndownSummary = renderDeckSummaryParts([
    totalCards > 0 ? { key: 'settled', text: `${settled}/${totalCards} settled (${settledPct}%)`, color: settled > 0 ? '#22c55e' : null, bold: settled > 0 } : { key: 'settled', text: 'no scope yet' },
    { key: 'left', text: `${burnRemaining} left`, color: burnRemaining > 0 ? '#f59e0b' : null },
    burnClosedToday > 0 ? { key: 'today', text: `+${burnClosedToday} today`, color: '#22c55e', bold: true } : null,
    burnEta ? { key: 'eta', text: `ETA ${burnEta}` } : null
  ])
  const milestoneRows = buildLaneMilestoneRows(view)
  const msTotalCards = milestoneRows.reduce((acc, m) => acc + m.total, 0)
  const msDoneCards = milestoneRows.reduce((acc, m) => acc + m.done, 0)
  const msRunningCards = milestoneRows.reduce((acc, m) => acc + m.running, 0)
  const msCiQueueCards = milestoneRows.reduce((acc, m) => acc + m.ciQueue, 0)
  const msPct = msTotalCards > 0 ? Math.round((msDoneCards / msTotalCards) * 100) : 0
  const milestonesSummary = !view
    ? 'loading…'
    : (milestoneRows.length > 0
        ? renderDeckSummaryParts([
            { key: 'tracks', text: `${milestoneRows.length} track${milestoneRows.length === 1 ? '' : 's'}` },
            msTotalCards > 0 ? { key: 'done', text: `${msDoneCards}/${msTotalCards} done (${msPct}%)`, color: msDoneCards > 0 ? '#22c55e' : null, bold: msDoneCards > 0 } : null,
            msRunningCards > 0 ? { key: 'running', text: `${msRunningCards} running`, color: '#3b82f6', bold: true } : null,
            msCiQueueCards > 0 ? { key: 'ciq', text: `${msCiQueueCards} CI/Q`, color: '#f59e0b', bold: true } : null
          ])
        : 'no milestones')

  const inFlightRows = buildLaneInFlightRows(view, activeNowCards)
  const inFlightWorkers = new Set(inFlightRows.map(r => r.worker).filter(Boolean)).size
  const longestNowLabel = inFlightRows.length > 0 && inFlightRows[0].nowLabel !== '—' ? inFlightRows[0].nowLabel : ''
  const inflightSummary = !view && inFlightRows.length === 0
    ? 'loading…'
    : (inFlightRows.length > 0
        ? renderDeckSummaryParts([
            { key: 'active', text: `${inFlightRows.length} active`, color: '#3b82f6', bold: true },
            inFlightWorkers > 0 ? { key: 'workers', text: `${inFlightWorkers} worker${inFlightWorkers === 1 ? '' : 's'}`, color: '#3b82f6' } : null,
            longestNowLabel ? { key: 'longest', text: `longest ${longestNowLabel}`, color: 'var(--foreground)' } : null
          ])
        : '0 active')

  const dagNodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const dagCardById = buildDagCardMap(view)
  const dagBlocked = dagNodes.filter(n => /block/i.test(resolveDagNodeStatus(n, dagCardById, ''))).length
  const dagSummary = !view
    ? 'loading…'
    : (dagNodes.length
        ? renderDeckSummaryParts([
            { key: 'nodes', text: `${dagNodes.length} node${dagNodes.length === 1 ? '' : 's'}` },
            dagBlocked ? { key: 'blocked', text: `${dagBlocked} blocked`, color: '#ef4444', bold: true } : null
          ])
        : 'no dependency nodes')
  const activeRoleCount = roleTimeline.filter(r => (Number(r?.active_count) || 0) > 0).length
  const activePresetLabel = policy.presets.find(p => p.id === policy.activePreset)?.label || ''
  const soonCount = workingSoonCards.length || row.ready || 0
  const opsSummary = renderDeckSummaryParts([
    { key: 'soon', text: `${soonCount} soon`, color: soonCount > 0 ? '#06b6d4' : null },
    { key: 'roles', text: `${activeRoleCount}/${CANONICAL_DECK_ROLES.length} roles active`, color: activeRoleCount > 0 ? '#22c55e' : null, bold: activeRoleCount > 0 },
    activePresetLabel ? { key: 'preset', text: activePresetLabel } : null
  ])
  // Circuit-breaker tripped cards (strictly from Aurora CP's circuit_breaker.tripped flag)
  const CB_VETTER_STALL_MS = 10 * 60 * 1000
  const parseCbCardTsMs = card => {
    const raw = str(card?.circuit_breaker?.triggered_at ?? card?.updated_at ?? card?.updatedAt ?? card?.up).trim()
    if (!raw) return null
    const hasTz = /([zZ]|[+-]\d{2}:?\d{2})$/.test(raw)
    const normalized = !hasTz && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)
      ? `${raw.replace(' ', 'T')}Z`
      : raw
    const ms = Date.parse(normalized)
    return Number.isFinite(ms) ? ms : null
  }
  const cbNowMs = Date.now()
  const classifyCbCard = card => {
    const bk = str(card?.blockKind ?? card?.block_kind).trim().toLowerCase()
    if (bk === 'owning_session') {
      const tsMs = parseCbCardTsMs(card)
      if (tsMs !== null) {
        const ageMs = cbNowMs - tsMs
        if (ageMs >= -120000 && ageMs <= CB_VETTER_STALL_MS) {
          return { isTriaging: true, tone: '#f59e0b', ageMinutes: Math.max(0, Math.floor(ageMs / 60000)) }
        }
        if (ageMs > CB_VETTER_STALL_MS) {
          return { isTriaging: false, tone: '#ef4444', ageMinutes: Math.floor(ageMs / 60000) }
        }
      }
    }
    return { isTriaging: false, tone: '#ef4444', ageMinutes: null }
  }
  const viewTelemetryCards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
  const cbTrippedCards = viewTelemetryCards
    .filter(c => {
      if (!c || !(c.cbTripped === true || c.cb_tripped === true || c.circuit_breaker?.tripped === true)) return false
      const st = str(c.st ?? c.status).toLowerCase()
      return st !== 'done' && st !== 'archived' && st !== 'cancelled'
    })
    .sort((a, b) => Number(classifyCbCard(a).isTriaging) - Number(classifyCbCard(b).isTriaging))
  const cbRedCards = cbTrippedCards.filter(c => !classifyCbCard(c).isTriaging)
  const cbTriagingCards = cbTrippedCards.filter(c => classifyCbCard(c).isTriaging)
  const viewCbCount = view?.telemetry?.metrics?.cbTrippedCount ?? view?.telemetry?.metrics?.cb_tripped
  const effectiveCbTripped = viewCbCount != null
    ? Math.max(cbTrippedCards.length, Number(viewCbCount) || 0)
    : Math.max(cbTrippedCards.length, row.cbTripped || 0)
  const effectiveRedCbCount = cbRedCards.length + Math.max(0, effectiveCbTripped - cbTrippedCards.length)
  const cbSectionIsAmber = cbTrippedCards.length > 0 && cbRedCards.length === 0
  const cbSectionColor = cbSectionIsAmber ? '#f59e0b' : '#ef4444'

  // Health / Error / Throttle messages
  const laneViewError = str(loopViewErrorByLane?.[laneKey] || '').trim()
  const serverViewStaleError = view?.view_stale ? str(view?.view_stale_error || '').trim() : ''
  const healthAlerts = []
  const hasThrottleAlert = Boolean(effectivePaused || isCiRed || row.isThrottled)
  if (effectivePaused) healthAlerts.push({ tone: '#f59e0b', text: 'Lane paused (no new runs)' })
  if (isCiRed) healthAlerts.push({ tone: '#ef4444', text: 'Main CI broken' })
  else if (row.isThrottled) healthAlerts.push({ tone: '#f59e0b', text: concAttr.badgeLabel || `Concurrency capped (${row.running}/${effectiveCap ?? '—'})` })
  if (effectiveRedCbCount > 0) healthAlerts.push({ tone: '#ef4444', text: `${effectiveCbTripped} circuit-breaker card${effectiveCbTripped === 1 ? '' : 's'} tripped` })
  else if (cbTriagingCards.length > 0) healthAlerts.push({ tone: '#f59e0b', text: `${cbTriagingCards.length} circuit-breaker card${cbTriagingCards.length === 1 ? '' : 's'} in Auto-Vetter triage` })
  if (laneViewError) healthAlerts.push({ tone: '#f59e0b', text: `View refresh failed (showing cached): ${firstLine(laneViewError).slice(0, 80)}` })
  else if (serverViewStaleError) healthAlerts.push({ tone: '#f59e0b', text: `View stale (server refresh failed): ${firstLine(serverViewStaleError).slice(0, 80)}` })
  if (str(loop?.pass?.last_error).trim()) healthAlerts.push({ tone: '#ef4444', text: `Manager cron error: ${firstLine(loop.pass.last_error).slice(0, 90)}` })
  const noTasksActive = row.running === 0 && row.ready === 0 && (row.scheduled || 0) === 0 && activeNowCards.length === 0 && workingSoonCards.length === 0


  return jsxs('div', {
    'data-slot': 'lane-deck-pane',
    'data-lane': laneKey,
    'data-mode': 'detail',
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      overflowY: 'auto',
      borderLeft: `1px solid ${C.border}`,
      background: 'var(--background)'
    },
    children: [
      // ── 1. Sticky Vitals HUD ────────────────────────────────────────────────
      renderLaneHud({
        store,
        row,
        statusBadge,
        throttleOpen,
        isCiRed,
        effectiveCap,
        setQuickIdeaOpen,
        laneKey,
        loopViewLoading,
        quickIdeaOpen,
        quickIdeaText,
        setQuickIdeaText,
        loop,
        actionBusy,
        noTasksActive,
        waitingTotal,
        asksStale,
        rawPendingIdeas,
        liveTpm,
        settledPct,
        inCiMq,
        healthAlerts,
        hasThrottleAlert,
        totalCards,
        settled
      }),

      // ── 2. Interactive Throttle & Concurrency Governor Drawer ───────────────
      throttleOpen
        ? renderThrottleDrawer({ effectiveCap, canClearConcurrency: row.canClearConcurrency, effectivePaused, pauseEpoch, renderedGateway, lifecycleReady, selectedGateway, actionBusy, store, laneKey })
        : null,

      // ── Body Container ──────────────────────────────────────────────────────
      jsxs('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 12px 18px' },
        children: [
          // ── 2b. Red Main CI Incident Spotlight (Broken duration, Fixer, Progress) ──
          mainIncident
            ? renderMainIncident({ mainIncident, store })
            : null,

          // ── 3. Meta-Operations (Accelerate Graph & Retro): collapsible, collapsed by default ──
          renderMetaOperations({
            metaSummary,
            deckSections,
            toggleSection,
            isAccelRunning,
            accelTl,
            actionBusy,
            store,
            laneKey,
            accelLastNum,
            guardianSummary,
            inCiMq,
            loop,
            isRetroRunning,
            retroLastNum
          }),

          // ── 3b. Circuit-Breaker Tripped Cards (amber while fresh in Auto-Vetter triage, red if stalled >10m or human) ─
          cbTrippedCards.length > 0
            ? renderCircuitBreakers({
              cbSectionIsAmber,
              cbSectionColor,
              cbTrippedCards,
              classifyCbCard,
              store,
              laneKey
            })
            : null,

          // ── 4. Pinned Waiting on You (Blocking Cards Only) ────────────────────
          renderWaitingAsks({
            waitingTotal,
            row,
            allLanesAskCount,
            store,
            waitingScope,
            asksStale,
            laneAttentionAsks,
            asksMeta
          }),

          // ── 4b. Ideas to Approve (Separate non-blocking review queue) ─────────
          rawPendingIdeas.length > 0
            ? renderPendingIdeas({
              ideasSummary,
              deckSections,
              toggleSection,
              rawPendingIdeas,
              laneKey,
              expandedIdeas,
              store,
              loop
            })
            : null,

          // ── 5. Collapsible Sections (Burndown | Milestone Progress | In Flight Right Now | Blocker DAG | Ops & Roles) ──
          // Independent panels, each collapsible to a one-line summary. Burndown & In Flight Right Now open by default; Milestones, Blocker DAG & Ops default minimized.
          renderLaneBurndown({ burndownSummary, deckSections, toggleSection, burnSeries }),

          renderLaneMilestones({
            milestonesSummary,
            deckSections,
            toggleSection,
            view,
            milestoneRows,
            laneKey,
            expandedMilestones,
            unstackedCompletedMilestones,
            unstackedMilestoneDoneCards,
            store
          }),

          renderLaneInFlight({
            inflightSummary,
            deckSections,
            toggleSection,
            view,
            inFlightRows,
            store
          }),

          renderLaneDag({ dagSummary, deckSections, toggleSection, view, store, laneKey }),

          // ── Ops & Roles (Roles + Frequencies + Session Logs + Work Queues)
          renderLaneOperations({
            opsSummary,
            deckSections,
            toggleSection,
            policy,
            actionBusy,
            store,
            laneKey,
            policyTtls,
            setPolicyTtls,
            view,
            loop,
            roleRowByKey,
            roleInspector,
            workingSoonCards,
            row
          })
        ]
      })
    ]
  })
}

function renderLaneFleet({ rows, store }) {
  const totalRun = rows.reduce((s, r) => s + r.running, 0)
  const totalTpm = rows.reduce((s, r) => s + r.tokensPerMin, 0)
  const totalAsks = rows.reduce((s, r) => s + r.needsYou, 0)
  return jsxs('div', {
    'data-slot': 'lane-deck-pane',
    'data-mode': 'portfolio',
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      overflowY: 'auto',
      borderLeft: `1px solid ${C.border}`,
      background: 'var(--background)'
    },
    children: [
      jsxs('div', {
        'data-slot': 'lane-deck-portfolio-header',
        style: {
          position: 'sticky',
          top: 0,
          zIndex: 5,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          padding: '10px 12px',
          borderBottom: `1px solid ${C.border}`,
          background: 'var(--background)'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 7 },
            children: [
              jsx('strong', { style: { fontSize: '0.84rem' }, children: 'All Lanes · Fleet Deck' }),
              jsx('span', { style: { fontSize: '0.68rem', color: '#22c55e', fontWeight: 650, fontVariantNumeric: 'tabular-nums' }, children: `${totalRun} running` }),
              jsx('span', { style: { fontSize: '0.68rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `· ${fmtLaneTokensPerMin(totalTpm)} tok/m` }),
              totalAsks > 0
                ? jsx('span', { style: { padding: '1px 6px', borderRadius: 999, background: 'color-mix(in srgb, #ef4444 16%, transparent)', color: '#ef4444', fontSize: '0.64rem', fontWeight: 700 }, children: `${totalAsks} waiting` })
                : null
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                title: 'Open full-width Loops page',
                onClick: () => store.openLoopsPortfolio?.(),
                style: { height: 22, padding: '0 7px', fontSize: '0.68rem' },
                children: 'Full View ⤢'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'close-lane-deck',
                title: 'Collapse Right Column',
                onClick: () => store.setLaneDeckOpen?.(false),
                style: { height: 22, padding: '0 6px', fontSize: '0.68rem' },
                children: '✕'
              })
            ]
          })
        ]
      }),
      jsx('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 7, padding: 12 },
        children: rows.map(r => {
          const statusCol = r.needsYou > 0 ? '#ef4444' : (r.isThrottled || r.isPaused ? '#f59e0b' : (r.running > 0 ? '#22c55e' : C.muted))
          const statusLbl = r.isPaused ? 'PAUSED' : (r.isThrottled ? 'THROTTLED' : (r.running > 0 ? 'RUNNING' : 'IDLE'))
          return jsxs('button', {
            type: 'button',
            'data-slot': 'lane-deck-portfolio-card',
            'data-lane': r.lane,
            onClick: () => store.selectSidebarLane?.(r.lane),
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 5,
              padding: '9px 11px',
              borderRadius: 9,
              border: `1px solid ${r.needsYou > 0 ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)',
              textAlign: 'left',
              cursor: 'pointer',
              color: 'inherit'
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', gap: 6 },
                    children: [
                      jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: statusCol } }),
                      jsx('strong', { style: { fontSize: '0.8rem' }, children: r.title }),
                      jsx('span', { style: { padding: '1px 5px', borderRadius: 4, border: `1px solid color-mix(in srgb, ${statusCol} 45%, transparent)`, color: statusCol, fontSize: '0.58rem', fontWeight: 700 }, children: statusLbl })
                    ]
                  }),
                  jsx('span', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${fmtLaneTokensPerMin(r.tokensPerMin)} tok/m` })
                ]
              }),
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 10, fontSize: '0.69rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: [
                  jsx('span', { style: { color: r.running > 0 ? '#22c55e' : C.muted, fontWeight: 600 }, children: `${r.running}/${r.maxSlots ?? '∞'} lane limit` }),
                  jsx('span', { children: `${r.ready} ready` }),
                  r.needsYou > 0
                    ? jsx('span', { style: { color: '#ef4444', fontWeight: 700 }, children: `${r.needsYou} waiting on you` })
                    : jsx('span', { children: '0 waiting' })
                ]
              })
            ]
          }, r.lane)
        })
      })
    ]
  })
}
