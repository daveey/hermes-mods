import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  describeConcurrencyAttribution,
  normalizeLoopSpecs,
  str
} from './aurora-client.js'
import { LoopsDagView } from './deck-dag.js'
import { LaneGuardianPanel } from './deck-guardian.js'
import { renderProgressTab } from './deck-loops-progress.js'
import { renderCardExplorer, renderSupplyTab } from './deck-loops-supply.js'
import { renderRolesTab } from './deck-role-roi.js'
import { extractPrNum, loopToneColor } from './deck-status.js'

export function renderLoopsDetail({
  loopViewByLane,
  selectedGateway,
  selectedLane,
  etaMode,
  addSoak,
  explorerStatus,
  groupFilter,
  explorerQuery,
  store,
  selectedTab,
  loops,
  projectRoleMixes,
  loopsData,
  setShowManagerLog,
  setShowIdeaModal,
  loopViewLoading,
  renderHealthBanner,
  actionBusy,
  loopViewError,
  showManagerLog,
  showIdeaModal,
  ideaTitle,
  setIdeaTitle,
  ideaPriority,
  setIdeaPriority,
  ideaCreateIssue,
  setIdeaCreateIssue,
  setEtaMode,
  setAddSoak,
  chartMode,
  setChartMode,
  attention,
  decidedSpecs,
  setExplorerStatus,
  setExplorerQuery,
  roleMetric,
  setRoleMetric
}) {
  const view = loopViewByLane?.[selectedLane] || null
  const header = view?.header || {}
  const telemetry = view?.telemetry || {}
  const metrics = telemetry.metrics || {}
  const cardSt = c => str(c.st ?? c.status).toLowerCase()
  const cardMs = c => str(c.ms ?? c.group ?? c.milestone ?? '')
  const cardRc = c => Number(c.rc ?? c.run_count ?? c.runs ?? 0) || 0
  const cardMr = c => Math.max(1, Number(c.mr ?? c.max_runs ?? 5) || 5)
  const cardPr = extractPrNum
  const cardWait = c => str(c.wait?.note ?? c.wait_note ?? '')
  const cardWk = c => str(c.wk ?? c.worker ?? c.lease?.owner ?? c.lease?.worker_id ?? '')
  const fmtEta = v => {
    if (v == null || v === '') return '—'
    if (typeof v === 'number' && Number.isFinite(v)) return `${Number(v.toFixed(1))}d`
    return str(v)
  }

  const pipeline = header.pipeline && typeof header.pipeline === 'object' ? header.pipeline : {}
  const headerCounts = header.counts && typeof header.counts === 'object' ? header.counts : {}
  const allCards = Array.isArray(telemetry.cards) ? telemetry.cards : []
  const settled = Number(metrics.done ?? metrics.settled ?? header.done ?? header.settled ?? 0) || 0
  const running = Number(
    pipeline.running ??
    header.concurrency?.running ??
    header.concurrency?.active ??
    headerCounts.running ??
    metrics.running ??
    header.running ??
    0
  ) || 0
  const prCiCount = Number(
    pipeline.pr_ci ??
    metrics.pr_ci ??
    metrics.in_ci ??
    allCards.filter(c => ['ci', 'ci_waiting'].includes(cardSt(c)) || ['github_pr_checks', 'github_run'].includes(str(c.wait?.kind).toLowerCase())).length
  ) || 0
  const mqCount = Number(
    pipeline.merge_queue ??
    metrics.merge_queue ??
    allCards.filter(c => cardSt(c) === 'merge_queue' || str(c.wait?.kind).toLowerCase() === 'merge_queue').length
  ) || 0
  const inCiCount = Number(pipeline.in_ci_mq ?? metrics.in_ci_mq ?? (prCiCount + mqCount)) || 0
  const maxConc = view?.lane_summary && 'max_concurrent_runs' in view.lane_summary
    ? view.lane_summary.max_concurrent_runs
    : header.concurrency?.max ?? header.lane?.max_concurrent_runs ?? header.max_concurrent_runs ?? metrics.max_concurrent_runs ?? null
  const total = Math.max(settled + running, Number(metrics.total ?? header.total ?? 0) || 0)
  const pct = total > 0 ? Math.round((settled / total) * 100) : 0
  const cbTripped = Number(metrics.cbTrippedCount ?? metrics.cb_tripped ?? 0) || 0
  const paused = Boolean(view?.lane_summary?.paused ?? header.lane_paused ?? header.paused)
  const nextGate = telemetry.nextFanoutGate || null
  const nextGateKey = nextGate ? str(nextGate.nodeKey ?? nextGate.cardId ?? nextGate.key ?? nextGate.card_id ?? nextGate.id) : ''
  const nextGateUnblocks = nextGate ? (Number(nextGate.downstreamCount ?? nextGate.unblocks ?? 0) || 0) : 0
  const nextGateGroups = Array.isArray(nextGate?.unlockedGroups) ? nextGate.unlockedGroups : []
  const nextGateHumanHold = Boolean(nextGate?.hasHumanHold)
  const rootBlockers = Array.isArray(telemetry.rootBlockers) ? telemetry.rootBlockers : []
  const spineServices = Array.isArray(telemetry.spineServices) ? telemetry.spineServices : []
  const workers = Array.isArray(telemetry.workers) ? telemetry.workers : []
  const groups = Array.isArray(telemetry.groups) ? telemetry.groups : []
  const inFlight = Array.isArray(view?.active) && view.active.length ? view.active : allCards.filter(c => ['running', 'in_progress', 'blocked', 'ci', 'merge_queue'].includes(cardSt(c)))
  const kaizen = telemetry.kaizen || {}
  const waterfall = Array.isArray(kaizen.waterfall) ? kaizen.waterfall : []
  const probes = Array.isArray(kaizen.probes) ? kaizen.probes : []
  const specs = normalizeLoopSpecs(view)
  const ideas = Array.isArray(kaizen.ideas) ? kaizen.ideas : []

  const rolesRoi = telemetry.rolesAndRoi || {}
  const roiFunnel = rolesRoi.funnel || {}
  const fProposed = Number(roiFunnel.proposed ?? 0) || 0
  const fPassed = Number(roiFunnel.passed ?? 0) || 0
  const fKilled = Number(roiFunnel.rejected ?? 0) || 0
  const fAuto = Number(roiFunnel.auto_approved ?? 0) || 0
  const fInbox = Number(roiFunnel.inbox_escalated ?? 0) || 0
  const fShipped = Number(roiFunnel.shipped ?? 0) || 0
  const discoveryOverheadPct = Number(rolesRoi.discoveryOverheadPct ?? 0) || 0
  const discoveryTargetPct = Number(rolesRoi.discoveryTargetPct ?? 20) || 20
  const discoveryWithinBudget = discoveryOverheadPct <= discoveryTargetPct
  const popQuizCount = Number(rolesRoi.popQuizCount ?? 0) || 0
  const calItems = Array.isArray(rolesRoi.calibration) ? rolesRoi.calibration : []
  const calMedianRaw = rolesRoi.calibrationMedianRatio ?? null
  const settledWithP90 = calItems.filter(it => it.actual_cost_usd != null && it.cost_p90 != null)
  const calWithinP90Raw = settledWithP90.length > 0
    ? Math.round((settledWithP90.filter(it => Number(it.actual_cost_usd) <= Number(it.cost_p90)).length / settledWithP90.length) * 100)
    : null
  const roleRows = Array.isArray(rolesRoi.byRole) ? rolesRoi.byRole : []
  const scannerRows = Array.isArray(rolesRoi.byLens) ? rolesRoi.byLens : []

  const soakDays = Number(metrics.soakDays ?? metrics.soak_days ?? 2) || 2
  const baseEta = etaMode === 'burst'
    ? fmtEta(metrics.burstEtaDays ?? metrics.eta_burst)
    : fmtEta(metrics.rollingEtaDays ?? metrics.eta_rolling ?? metrics.eta)
  const etaDisplay = addSoak && baseEta !== '—' ? `${baseEta} + ${soakDays}d soak` : baseEta

  const filteredExplorerCards = allCards.filter(c => {
    const st = cardSt(c)
    if (explorerStatus === 'running' && !['running', 'in_progress'].includes(st)) return false
    if (explorerStatus === 'ci' && !['ci', 'merge_queue', 'ci_waiting'].includes(st)) return false
    if (explorerStatus === 'dep_gated' && !['dep_gated', 'blocked', 'waiting'].includes(st)) return false
    if (explorerStatus === 'done' && !['done', 'settled', 'completed'].includes(st)) return false
    if (groupFilter && groupFilter !== 'all' && cardMs(c) !== groupFilter) return false
    if (explorerQuery.trim()) {
      const q = explorerQuery.trim().toLowerCase()
      if (!`${str(c.title)} ${str(c.id || c.card_id)} ${cardMs(c)}`.toLowerCase().includes(q)) return false
    }
    return true
  })

  const subtabs = [
    { id: 'progress', label: 'Burndown & Tracks' },
    { id: 'dag', label: 'Critical-Path DAG' },
    { id: 'kaizen', label: 'Supply, Specs & Probes' },
    { id: 'explorer', label: 'Card Explorer' },
    { id: 'roles', label: 'Roles & ROI' }
  ]

  return jsxs('div', {
    'data-slot': 'loops-page',
    'data-mode': 'detail',
    'data-lane': selectedLane,
    style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 14px 16px', height: '100%', overflow: 'auto' },
    children: [
      // Top Switcher Bar
      renderDetailTopBar({
        store,
        selectedLane,
        selectedTab,
        loops,
        projectRoleMixes,
        loopsData,
        setShowManagerLog,
        setShowIdeaModal,
        loopViewLoading
      }),

      // System Health / Stall Alert Banner (always visible in header when active)
      renderHealthBanner(),

      // Missing Lane Banner
      view?.lane_status === 'missing_lane'
        ? jsx('div', {
            'data-slot': 'loops-missing-lane-banner',
            style: { padding: '9px 12px', color: '#f59e0b', fontSize: '0.8rem' },
            children: `Lane "${selectedLane}" is configured locally but not yet registered in Aurora Control Plane.`
          })
        : null,

      loopViewError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: loopViewError }) : null,

      // Inline Manager Log Modal
      showManagerLog
        ? jsxs('div', {
            'data-slot': 'loops-manager-log-modal',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.accent}`, background: 'color-mix(in srgb, var(--foreground) 4%, var(--background, #18181b))', display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                children: [
                  jsx('strong', { style: { fontSize: '0.82rem' }, children: `Manager Log · ${selectedLane}` }),
                  jsx('button', { type: 'button', className: BTN, onClick: () => setShowManagerLog(false), children: 'Close' })
                ]
              }),
              jsx('pre', {
                style: { margin: 0, maxHeight: 180, overflow: 'auto', fontSize: '0.72rem', whiteSpace: 'pre-wrap', color: C.muted },
                children: Array.isArray(header.manager_log) ? header.manager_log.join('\n') : str(header.manager_log || 'No recent manager log entries.')
              })
            ]
          })
        : null,

      // Inline + New Idea Modal
      showIdeaModal
        ? renderNewIdeaModal({
          selectedLane,
          setShowIdeaModal,
          ideaTitle,
          setIdeaTitle,
          ideaPriority,
          setIdeaPriority,
          ideaCreateIssue,
          setIdeaCreateIssue,
          actionBusy,
          store,
          header
        })
        : null,

      // Header Card: Spine/Probes + Worker Fleet + Concurrency Slider + Pause/Resume + R4 Pill
      renderDetailHeader({
        loops,
        selectedLane,
        projectRoleMixes,
        loopsData,
        view,
        maxConc,
        header,
        actionBusy,
        metrics,
        spineServices,
        store,
        paused,
        selectedGateway,
        running,
        workers
      }),

      // Lane Guardian Panel (mode toggle, manual triggers, retro meter, bottlenecks/suggestions, recent actions)
      renderDetailGuardian({
        loops,
        selectedLane,
        loopsData,
        projectRoleMixes,
        view,
        actionBusy,
        store
      }),

      // 4 Sub-Tabs
      jsx('div', {
        'data-slot': 'loops-subtabs',
        role: 'tablist',
        style: { display: 'flex', gap: 4, borderBottom: `1px solid ${C.border}`, paddingBottom: 4 },
        children: subtabs.map(t => {
          const active = selectedTab === t.id
          return jsx('button', {
            type: 'button',
            role: 'tab',
            'data-loop-tab': t.id,
            'aria-selected': active ? 'true' : 'false',
            onClick: () => store.$selectedLoopTab.set(t.id),
            style: {
              height: 22,
              padding: '0 8px',
              borderRadius: 5,
              border: active ? `1px solid ${C.accent}` : `1px solid transparent`,
              background: active ? 'color-mix(in srgb, var(--accent) 12%, transparent)' : 'transparent',
              color: active ? 'var(--foreground)' : C.muted,
              fontSize: '0.73rem',
              fontWeight: active ? 650 : 500,
              cursor: 'pointer'
            },
            children: t.label
          }, t.id)
        })
      }),

      // Tab 1: Burndown & Tracks (`progress`)
      selectedTab === 'progress'
        ? renderProgressTab({
          settled,
          total,
          pct,
          running,
          inCiCount,
          maxConc,
          mqCount,
          prCiCount,
          cbTripped,
          nextGate,
          nextGateKey,
          store,
          nextGateHumanHold,
          nextGateUnblocks,
          nextGateGroups,
          setEtaMode,
          etaMode,
          etaDisplay,
          addSoak,
          setAddSoak,
          soakDays,
          rootBlockers,
          chartMode,
          setChartMode,
          telemetry,
          groups,
          view,
          inFlight,
          cardSt,
          cardRc,
          cardMr,
          cardPr,
          cardWait,
          cardWk,
          attention
        })
        : null,

      // Tab 2: Critical-Path DAG (`dag`)
      selectedTab === 'dag' ? jsx(LoopsDagView, { store, view, lane: selectedLane }) : null,

      // Tab 3: Supply, Specs & Probes (`kaizen`)
      selectedTab === 'kaizen'
        ? renderSupplyTab({
          waterfall,
          specs,
          probes,
          ideas,
          actionBusy,
          store,
          selectedLane,
          header,
          decidedSpecs
        })
        : null,

      // Tab 4: Card Explorer (`explorer`)
      selectedTab === 'explorer'
        ? renderCardExplorer({
          explorerStatus,
          setExplorerStatus,
          groupFilter,
          store,
          groups,
          explorerQuery,
          setExplorerQuery,
          filteredExplorerCards,
          cardSt,
          cardMs,
          cardRc,
          cardMr,
          view
        })
        : null,

      // Tab 5: Roles & ROI (`roles`)
      selectedTab === 'roles'
        ? renderRolesTab({
          loops,
          selectedLane,
          projectRoleMixes,
          rolesRoi,
          store,
          fProposed,
          fPassed,
          fKilled,
          fAuto,
          fInbox,
          fShipped,
          discoveryWithinBudget,
          discoveryTargetPct,
          discoveryOverheadPct,
          popQuizCount,
          calMedianRaw,
          calWithinP90Raw,
          telemetry,
          roleRows,
          roleMetric,
          setRoleMetric,
          scannerRows,
          calItems
        })
        : null
    ]
  })
}

function renderDetailTopBar({
  store,
  selectedLane,
  selectedTab,
  loops,
  projectRoleMixes,
  loopsData,
  setShowManagerLog,
  setShowIdeaModal,
  loopViewLoading
}) {
  return jsxs('div', {
    'data-slot': 'loops-detail-topbar',
    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
    children: [
      jsx('button', { type: 'button', className: BTN, 'data-action': 'loops-back-portfolio', style: { height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => store.openLoopsPortfolio?.(), children: '← Portfolio' }),
      jsxs('select', {
        'data-slot': 'loops-lane-select',
        value: selectedLane,
        onChange: e => store.openLoopDetail?.(e.target.value, selectedTab),
        style: { height: 22, padding: '0 6px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.75rem', fontWeight: 600 },
        children: (() => {
          const seenOpt = new Set()
          const opts = []
          const addOpt = (ln, lbl) => {
            const k = str(ln).trim()
            if (!k || seenOpt.has(k)) return
            seenOpt.add(k)
            opts.push({ lane: k, label: str(lbl || k) })
          }
          for (const l of loops) addOpt(l.lane, l.title || l.repo_name || l.lane)
          for (const p of projectRoleMixes) addOpt(p.lane, p.title || p.lane)
          for (const l of (Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : [])) addOpt(l.lane || l.name, l.title || l.lane || l.name)
          addOpt(selectedLane, selectedLane)
          return opts.map(o => jsx('option', { value: o.lane, children: o.label }, o.lane))
        })()
      }),
      jsx('button', { type: 'button', className: BTN, 'data-action': 'open-manager-log', style: { height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => setShowManagerLog(v => !v), children: 'Manager Log' }),
      jsx('button', { type: 'button', className: BTN, 'data-action': 'open-new-idea', style: { ...ACCENT, height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => setShowIdeaModal(v => !v), children: '+ New Idea' }),
      jsx('button', { type: 'button', className: BTN, 'data-action': 'refresh-loop-view', style: { marginLeft: 'auto', height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => { void store.fetchLoopView?.(selectedLane); void store.fetchLoops?.({ silent: true }) }, children: loopViewLoading ? '…' : '↻' })
    ]
  })
}

function renderNewIdeaModal({
  selectedLane,
  setShowIdeaModal,
  ideaTitle,
  setIdeaTitle,
  ideaPriority,
  setIdeaPriority,
  ideaCreateIssue,
  setIdeaCreateIssue,
  actionBusy,
  store,
  header
}) {
  return jsxs('div', {
    'data-slot': 'loops-new-idea-modal',
    style: { padding: 12, borderRadius: 10, border: `1px solid ${C.accent}`, background: 'color-mix(in srgb, var(--foreground) 4%, var(--background, #18181b))', display: 'flex', flexDirection: 'column', gap: 8 },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
        children: [
          jsx('strong', { style: { fontSize: '0.82rem' }, children: `Record New Idea for ${selectedLane}` }),
          jsx('button', { type: 'button', className: BTN, onClick: () => setShowIdeaModal(false), children: 'Cancel' })
        ]
      }),
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' },
        children: [
          jsx('input', {
            type: 'text',
            'data-slot': 'new-idea-title',
            value: ideaTitle,
            placeholder: 'Idea title…',
            onChange: e => setIdeaTitle(e.target.value),
            style: { flex: '1 1 220px', height: 28, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.8rem' }
          }),
          jsxs('select', {
            'data-slot': 'new-idea-priority',
            value: ideaPriority,
            onChange: e => setIdeaPriority(e.target.value),
            style: { height: 28, borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.78rem' },
            children: ['P0', 'P1', 'P2', 'P3'].map(p => jsx('option', { value: p, children: p }, p))
          }),
          jsxs('label', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.75rem', color: C.muted },
            children: [
              jsx('input', { type: 'checkbox', checked: ideaCreateIssue, onChange: e => setIdeaCreateIssue(e.target.checked) }),
              jsx('span', { children: 'Create GitHub issue' })
            ]
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'submit-new-idea',
            style: ACCENT,
            disabled: actionBusy === 'idea' || !ideaTitle.trim(),
            onClick: async () => {
              const res = await store.submitLoopIdea?.({ lane: selectedLane, repo_path: header.repo_path || '', title: ideaTitle, priority: ideaPriority, create_github_issue: ideaCreateIssue })
              if (res) { setIdeaTitle(''); setShowIdeaModal(false) }
            },
            children: actionBusy === 'idea' ? 'Saving…' : 'Submit Idea'
          })
        ]
      })
    ]
  })
}

function renderDetailHeader({
  loops,
  selectedLane,
  projectRoleMixes,
  loopsData,
  view,
  maxConc,
  header,
  actionBusy,
  metrics,
  spineServices,
  store,
  paused,
  selectedGateway,
  running,
  workers
}) {
  const detailLoop = loops.find(l => str(l?.lane) === selectedLane) || null
  const detailProjMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane) || null
  const detailAurora = (loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' && !Array.isArray(loopsData.aurora_lanes)
    ? loopsData.aurora_lanes[selectedLane]
    : null)
    || (Array.isArray(loopsData?.lanes_without_loop)
      ? loopsData.lanes_without_loop.find(l => str(l?.lane || l?.name) === selectedLane)
      : null)
    || null
  const pauseEpoch = typeof view?.lane_summary?.paused === 'boolean' ? view.lane_summary.pause_epoch : header.pause_epoch
  const renderedGateway = view?.gateway
  const lifecycleReady = renderedGateway === selectedGateway && (
    typeof view?.lane_summary?.paused === 'boolean' || typeof header.lane_paused === 'boolean' || typeof header.paused === 'boolean'
  )
  const detailAttr = describeConcurrencyAttribution({
    max_concurrent_runs: maxConc,
    max_concurrent_runs_set_by: header.concurrency?.set_by ?? detailLoop?.max_concurrent_runs_set_by ?? detailProjMix?.max_concurrent_runs_set_by ?? detailAurora?.max_concurrent_runs_set_by ?? null,
    max_concurrent_runs_reason: header.concurrency?.reason ?? detailLoop?.max_concurrent_runs_reason ?? detailProjMix?.max_concurrent_runs_reason ?? detailAurora?.max_concurrent_runs_reason ?? null,
    max_concurrent_runs_expires_at: header.concurrency?.expires_at ?? header.concurrency?.pinned_until ?? detailLoop?.max_concurrent_runs_expires_at ?? detailProjMix?.max_concurrent_runs_expires_at ?? detailAurora?.max_concurrent_runs_expires_at ?? null
  })

  return jsxs('div', {
    'data-slot': 'loops-header-card',
    style: { display: 'flex', flexDirection: 'column', gap: 5, padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('h2', { style: { margin: 0, fontSize: '0.88rem', fontWeight: 700 }, children: str(header.title || header.repo_name || selectedLane) }),
          jsx('span', {
            'data-slot': 'loops-r4-pill',
            style: { padding: '1px 6px', borderRadius: 999, border: '1px solid color-mix(in srgb, #22c55e 45%, transparent)', background: 'color-mix(in srgb, #22c55e 12%, transparent)', color: '#22c55e', fontSize: '0.64rem', fontWeight: 650 },
            children: str(header.r4_health || metrics.r4_health || 'R4 OK')
          }),
          spineServices.length > 0
            ? jsxs('div', {
                'data-slot': 'loops-spine-pills',
                style: { display: 'inline-flex', flexWrap: 'wrap', gap: 4 },
                children: spineServices.map((svc, idx) => {
                  const isOk = svc.ok === true || ['ok', 'active', 'pass'].includes(str(svc.status).toLowerCase())
                  const dotColor = isOk ? '#22c55e' : (svc.ok === false ? '#ef4444' : loopToneColor(svc.status))
                  return jsxs('span', {
                    style: { display: 'inline-flex', alignItems: 'center', gap: 4, padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.64rem' },
                    children: [
                      jsx('span', { style: { width: 5, height: 5, borderRadius: '50%', background: dotColor } }),
                      jsx('span', { children: str(svc.name ?? svc.label ?? svc.id) })
                    ]
                  }, idx)
                })
              })
            : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' },
            children: [
              detailAttr.badgeLabel
                ? jsx('span', {
                    'data-slot': 'loops-concurrency-attribution',
                    'data-attribution': detailAttr.kind,
                    title: detailAttr.tooltip,
                    style: {
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 4,
                      padding: '1px 7px',
                      borderRadius: 999,
                      border: `1px solid color-mix(in srgb, ${detailAttr.color} 55%, transparent)`,
                      background: `color-mix(in srgb, ${detailAttr.color} 12%, transparent)`,
                      color: detailAttr.color,
                      fontSize: '0.64rem',
                      fontWeight: 700,
                      fontVariantNumeric: 'tabular-nums',
                      whiteSpace: 'nowrap'
                    },
                    children: detailAttr.badgeLabel
                  })
                : null,
              renderedGateway === selectedGateway && view?.lane_summary?.available_actions?.includes('clear_concurrency') && view?.lane_status !== 'missing_lane' ? jsx('button', {
                type: 'button', className: BTN, 'data-action': 'clear-legacy-concurrency',
                disabled: Boolean(actionBusy),
                onClick: () => void store.setLaneThrottle?.(selectedLane, { mode: 'uncapped', renderedGateway }),
                children: 'Clear legacy concurrency limit'
              }) : null,
              lifecycleReady && view?.lane_status !== 'missing_lane' ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-loop-pause',
                disabled: Boolean(actionBusy) || (paused && !Number.isSafeInteger(pauseEpoch)),
                style: { height: 20, padding: '0 7px', fontSize: '0.7rem' },
                onClick: () => void store.setLaneThrottle?.(selectedLane, { mode: paused ? 'resume' : 'pause', expectedEpoch: pauseEpoch, renderedGateway }),
                children: paused ? '▶ Resume' : '⏸ Pause'
              }) : null
            ]
          })
        ]
      }),
      workers.length > 0
        ? jsxs('div', {
            'data-slot': 'loops-worker-fleet',
            style: { display: 'flex', flexWrap: 'wrap', gap: 4, fontSize: '0.65rem', color: C.muted },
            children: workers.map((w, idx) =>
              jsx('span', {
                style: { padding: '1px 5px', borderRadius: 4, border: `1px solid ${C.border}`, fontVariantNumeric: 'tabular-nums' },
                children: `${str(w.name || w.id)} ${Number(w.active ?? w.busy ?? 0)}/${Number(w.max ?? w.capacity ?? w.slots ?? 0)}`
              }, idx)
            )
          })
        : null
    ]
  })
}

function renderDetailGuardian({ loops, selectedLane, loopsData, projectRoleMixes, view, actionBusy, store }) {
  const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
  const laneExtra = (Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []).find(l => str(l?.lane || l?.name) === selectedLane)
  const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
  const laneAurora = loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' ? loopsData.aurora_lanes[selectedLane] : null
  const guardianSource = view?.guardian
    ?? view?.lane_summary
    ?? laneLoop
    ?? laneExtra
    ?? laneMix
    ?? laneAurora
    ?? null
  return jsx(LaneGuardianPanel, {
    lane: selectedLane,
    guardian: guardianSource,
    busy: actionBusy,
    onUpdateMode: (ln, payload) => store.updateLaneGuardian?.(ln, payload),
    onTrigger: (ln, kind) => store.triggerLaneGuardian?.(ln, kind),
    onApplySuggestion: (ln, sid) => store.applyGuardianSuggestion?.(ln, sid),
    onDismissSuggestion: (ln, sid) => store.dismissGuardianSuggestion?.(ln, sid)
  })
}