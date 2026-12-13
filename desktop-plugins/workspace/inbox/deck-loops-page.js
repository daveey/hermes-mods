import { useValue } from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  EMPTY_LOOPS_ATOM,
  FALLBACK_BOOL_ATOM,
  str
} from './aurora-client.js'
import { renderLoopsDetail } from './deck-loops-detail.js'
import { renderLoopsPortfolio } from './deck-loops-portfolio.js'

export function LoopsPage({ store }) {
  const loopsData = useValue(store.$loopsData)
  const fleet = useValue(store.$loopsFleet || FALLBACK_BOOL_ATOM)
  const loopsWindow = useValue(store.$loopsWindow || EMPTY_LOOPS_ATOM)
  const loopsLoading = useValue(store.$loopsLoading)
  const loopsError = useValue(store.$loopsError)
  const mode = useValue(store.$loopsMode)
  const selectedLane = useValue(store.$selectedLoopLane)
  const selectedTab = useValue(store.$selectedLoopTab)
  const groupFilter = useValue(store.$explorerGroupFilter)
  const loopsGateway = useValue(store.$loopsGateway || FALLBACK_BOOL_ATOM)
  const loopViewByLane = useValue(store.$loopViewByLane)
  const loopViewLoading = useValue(store.$loopViewLoading)
  const loopViewError = useValue(store.$loopViewError)
  const actionBusy = useValue(store.$loopActionBusy)
  const decidedSpecs = useValue(store.$decidedSpecFiles || FALLBACK_BOOL_ATOM) || {}
  const unstackedCompletedMilestones = useValue(store.$unstackedCompletedMilestones || FALLBACK_BOOL_ATOM) || {}
  const setupRepoPath = useValue(store.$setupRepoPath)
  const setupPreview = useValue(store.$setupPreview)
  const setupPreviewLoading = useValue(store.$setupPreviewLoading)
  const setupPreviewError = useValue(store.$setupPreviewError)
  const attention = useValue(store.$attention)
  const [etaMode, setEtaMode] = useState('rolling') // 'burst' | 'rolling'
  const [addSoak, setAddSoak] = useState(false)
  const [chartMode, setChartMode] = useState('burn') // 'burn' | 'velocity'
  const [showManagerLog, setShowManagerLog] = useState(false)
  const [showIdeaModal, setShowIdeaModal] = useState(false)
  const [ideaTitle, setIdeaTitle] = useState('')
  const [ideaPriority, setIdeaPriority] = useState('P2')
  const [ideaCreateIssue, setIdeaCreateIssue] = useState(false)
  const [explorerStatus, setExplorerStatus] = useState('all')
  const [explorerQuery, setExplorerQuery] = useState('')
  const [setupLaneInput, setSetupLaneInput] = useState('')
  const [setupMergeMode, setSetupMergeMode] = useState('pr')
  const [setupRepoFilter, setSetupRepoFilter] = useState('')
  const [roleMetric, setRoleMetric] = useState('time') // 'time' | 'tokens' | 'cost'
  const [roleMixMinimized, setRoleMixMinimized] = useState(true)
  const [healthBannerMinimized, setHealthBannerMinimized] = useState(true)
  const [expandedProjects, setExpandedProjects] = useState({})
  useEffect(() => {
    store.setOnLoopsRoute?.(true)
    if (!loopsData?.loops?.length && !loopsLoading) void store.fetchLoops?.({ silent: true })
    return () => store.setOnLoopsRoute?.(false)
  }, [store])
  const loops = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const portfolioRoleMix = loopsData?.role_mix && typeof loopsData.role_mix === 'object' ? loopsData.role_mix : null
  const projectRoleMixes = Array.isArray(loopsData?.project_role_mixes) ? loopsData.project_role_mixes : []
  const rolePolicyPresets = loopsData?.role_policy_presets ?? loopsData?.rolePolicyPresets ?? null
  const unconfigured = Array.isArray(loopsData?.unconfigured_repos) ? loopsData.unconfigured_repos : []

  const systemHealth = loopsData?.system_health && typeof loopsData.system_health === 'object' ? loopsData.system_health : null
  const healthAlerts = Array.isArray(systemHealth?.alerts) ? systemHealth.alerts.filter(a => a && typeof a === 'object') : []
  const hasErrorAlert = healthAlerts.some(a => str(a.severity).toLowerCase() === 'error')
  const healthBannerTone = hasErrorAlert ? '#ef4444' : '#f59e0b'
  const healthBannerTitle = hasErrorAlert ? '⚠ System Health Alert' : '⚠ Loop Stall Warning'
  const healthBannerCountLabel = `${healthAlerts.length} ${healthAlerts.length === 1 ? 'issue' : 'issues'}`
  const healthBannerInlineSummary = healthAlerts.map(a => str(a.title || a.id || 'Health issue')).join(' · ')
  const healthBannerTooltip = healthAlerts
    .map(a => (a.detail ? `${str(a.title || a.id || 'Health issue')} — ${str(a.detail)}` : str(a.title || a.id || 'Health issue')))
    .join('\n')
  const toggleHealthBanner = () => setHealthBannerMinimized(v => !v)
  const renderHealthBanner = () => renderLoopsHealthBanner({
    healthAlerts,
    healthBannerMinimized,
    hasErrorAlert,
    healthBannerTooltip,
    toggleHealthBanner,
    healthBannerTone,
    healthBannerTitle,
    healthBannerCountLabel,
    healthBannerInlineSummary
  })

  // ── 1-Click Repo Loop Setup Wizard (`mode === 'setup'`) ──────────────────
  if (mode === 'setup') {
    return renderLoopsSetup({
      setupLaneInput,
      setupPreview,
      setupRepoPath,
      setupRepoFilter,
      unconfigured,
      store,
      renderHealthBanner,
      setupPreviewLoading,
      setupPreviewError,
      setSetupLaneInput,
      setupMergeMode,
      setSetupMergeMode,
      actionBusy,
      setSetupRepoFilter
    })
  }

  // ── Per-Repo / Campaign Flight Deck (`mode === 'detail'`) ────────────────
  if (mode === 'detail' && selectedLane) {
    return renderLoopsDetail({
      fleet,
      loopViewByLane,
      selectedGateway: store.selectedLoopsGateway?.() ?? loopsGateway,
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
      unstackedCompletedMilestones,
      setExplorerStatus,
      setExplorerQuery,
      rolePolicyPresets,
      roleMetric,
      setRoleMetric
    })
  }

  // ── Portfolio View (`mode === 'portfolio'`) ──────────────────────────────
  return renderLoopsPortfolio({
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
    fleet,
    roleMixMinimized,
    setRoleMixMinimized,
    expandedProjects,
    rolePolicyPresets
  })
}

function renderLoopsSetup({
  setupLaneInput,
  setupPreview,
  setupRepoPath,
  setupRepoFilter,
  unconfigured,
  store,
  renderHealthBanner,
  setupPreviewLoading,
  setupPreviewError,
  setSetupLaneInput,
  setupMergeMode,
  setSetupMergeMode,
  actionBusy,
  setSetupRepoFilter
}) {
  const suggestedLane = setupLaneInput || str(setupPreview?.suggested_lane || setupPreview?.lane || str(setupRepoPath).replace(/^.*\//, ''))
  const filesToCreate = Array.isArray(setupPreview?.files) ? setupPreview.files : []
  const q = setupRepoFilter.trim().toLowerCase()
  const filteredUnconfigured = q
    ? unconfigured.filter(r => `${str(r.repo_name || r.name)} ${str(r.repo_path || r.path)}`.toLowerCase().includes(q))
    : unconfigured
  return jsxs('div', {
    'data-slot': 'loops-page',
    'data-mode': 'setup',
    style: { display: 'flex', flexDirection: 'column', gap: 14, padding: '18px 22px', maxWidth: 820, margin: '0 auto', width: '100%', overflow: 'auto', height: '100%' },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 10 },
        children: [
          jsx('button', { type: 'button', className: BTN, 'data-action': 'loops-back-portfolio', onClick: () => store.openLoopsPortfolio?.(), children: '← Portfolio' }),
          jsx('h1', { style: { margin: 0, fontSize: '1.05rem', fontWeight: 700 }, children: 'Add / Configure Repo Loop' })
        ]
      }),
      renderHealthBanner(),
      jsxs('div', {
        'data-slot': 'loops-setup',
        style: { display: 'flex', flexDirection: 'column', gap: 12, padding: 14, borderRadius: 10, border: `1px solid ${C.border}` },
        children: [
          jsxs('div', {
            style: { display: 'flex', gap: 8, alignItems: 'center' },
            children: [
              jsx('input', {
                type: 'text',
                'data-slot': 'setup-repo-input',
                value: setupRepoPath,
                placeholder: '/path/to/repo',
                onChange: e => store.$setupRepoPath.set(e.target.value),
                style: { flex: 1, height: 30, padding: '0 10px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.8125rem' }
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'preview-loop-bootstrap',
                disabled: setupPreviewLoading || !str(setupRepoPath).trim(),
                onClick: () => void store.previewLoopBootstrap?.(setupRepoPath),
                children: setupPreviewLoading ? 'Inspecting…' : 'Preview'
              })
            ]
          }),
          setupPreviewError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: setupPreviewError }) : null,
          setupPreview
            ? jsxs('div', {
                'data-slot': 'setup-preview-card',
                style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 10, borderRadius: 8, background: 'color-mix(in srgb, var(--foreground) 3%, transparent)', fontSize: '0.8rem' },
                children: [
                  jsx('div', { style: { fontWeight: 650 }, children: `Detected: ${str(setupPreview.repo_name || suggestedLane)} (${str(setupPreview.stack || setupPreview.language || 'git repo')})` }),
                  filesToCreate.length > 0
                    ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: `Files to create: ${filesToCreate.join(', ')}` })
                    : null
                ]
              })
            : null,
          jsxs('div', {
            style: { display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center' },
            children: [
              jsxs('label', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.78rem' },
                children: [
                  jsx('span', { style: { color: C.muted }, children: 'Lane:' }),
                  jsx('input', {
                    type: 'text',
                    'data-slot': 'setup-lane-input',
                    value: suggestedLane,
                    onChange: e => setSetupLaneInput(e.target.value),
                    style: { width: 160, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.78rem' }
                  })
                ]
              }),
              jsxs('label', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.78rem' },
                children: [
                  jsx('span', { style: { color: C.muted }, children: 'Merge mode:' }),
                  jsxs('select', {
                    'data-slot': 'setup-merge-mode',
                    value: setupMergeMode,
                    onChange: e => setSetupMergeMode(e.target.value),
                    style: { height: 26, padding: '0 6px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.78rem' },
                    children: [
                      jsx('option', { value: 'pr', children: 'PR' }),
                      jsx('option', { value: 'merge_queue', children: 'Merge Queue' })
                    ]
                  })
                ]
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'confirm-loop-bootstrap',
                style: { ...ACCENT, marginLeft: 'auto' },
                disabled: actionBusy === 'bootstrap' || !str(setupRepoPath).trim(),
                onClick: () => void store.runLoopBootstrap?.({ repo_path: setupRepoPath, lane: suggestedLane, merge_mode: setupMergeMode }),
                children: actionBusy === 'bootstrap' ? 'Bootstrapping…' : 'Create & Start Repo Loop'
              })
            ]
          })
        ]
      }),
      unconfigured.length > 0
        ? jsxs('div', {
            'data-slot': 'loop-unconfigured-list',
            style: { display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('h2', { style: { margin: 0, fontSize: '0.85rem', fontWeight: 650, color: C.muted }, children: `Unconfigured Repos (${unconfigured.length})` }),
                  jsx('input', {
                    type: 'search',
                    'data-slot': 'setup-repo-filter',
                    value: setupRepoFilter,
                    placeholder: 'Filter repos…',
                    onChange: e => setSetupRepoFilter(e.target.value),
                    style: { width: 200, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.75rem' }
                  })
                ]
              }),
              ...filteredUnconfigured.map((repo, idx) => {
                const rp = str(repo.repo_path || repo.path || '')
                const subs = Array.isArray(repo.detected_subsystems) ? repo.detected_subsystems : []
                return jsxs('div', {
                  'data-slot': 'unconfigured-repo-row',
                  style: { display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.8rem' },
                  children: [
                    jsx('span', { style: { fontWeight: 600 }, children: str(repo.repo_name || repo.name || rp) }),
                    subs.length > 0
                      ? jsx('span', { style: { fontSize: '0.68rem', color: C.muted, padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}` }, children: subs.join(', ') })
                      : null,
                    jsx('span', { style: { fontSize: '0.72rem', color: C.muted, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: rp }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'setup-repo-loop',
                      onClick: () => store.openLoopSetup?.(rp),
                      children: 'Configure →'
                    })
                  ]
                }, rp || idx)
              })
            ]
          })
        : null
    ]
  })
}

function renderLoopsHealthBanner({
  healthAlerts,
  healthBannerMinimized,
  hasErrorAlert,
  healthBannerTooltip,
  toggleHealthBanner,
  healthBannerTone,
  healthBannerTitle,
  healthBannerCountLabel,
  healthBannerInlineSummary
}) {
  if (healthAlerts.length === 0) return null
  const min = healthBannerMinimized
  return jsxs('div', {
    'data-slot': 'loops-health-banner',
    'data-severity': hasErrorAlert ? 'error' : 'warn',
    'data-minimized': min ? 'true' : 'false',
    role: 'alert',
    ...(min ? { title: healthBannerTooltip } : {}),
    onClick: () => {
      if (!min) {
        const sel = typeof globalThis.getSelection === 'function' ? String(globalThis.getSelection() || '') : ''
        if (sel) return
      }
      toggleHealthBanner()
    },
    style: {
      display: 'flex',
      ...(min ? { alignItems: 'center', gap: 8, padding: '7px 12px', overflow: 'hidden' } : { flexDirection: 'column', gap: 6, padding: '10px 12px' }),
      borderRadius: 10,
      border: `1px solid color-mix(in srgb, ${healthBannerTone} 55%, var(--border))`,
      background: `color-mix(in srgb, ${healthBannerTone} 10%, transparent)`,
      fontSize: '0.75rem',
      cursor: 'pointer',
      flexShrink: 0
    },
    children: [
      jsxs('button', {
        type: 'button',
        'data-action': 'toggle-health-banner',
        'aria-expanded': min ? 'false' : 'true',
        'aria-label': `${healthBannerTitle} (${healthBannerCountLabel}) — click to ${min ? 'expand' : 'collapse'}`,
        onClick: e => { e?.stopPropagation?.(); toggleHealthBanner() },
        style: {
          display: min ? 'inline-flex' : 'flex',
          ...(min ? { whiteSpace: 'nowrap', flexShrink: 0 } : { width: '100%', textAlign: 'left' }),
          alignItems: 'center',
          gap: 6,
          background: 'transparent',
          border: 'none',
          padding: 0,
          fontFamily: 'inherit',
          color: healthBannerTone,
          fontWeight: 700,
          fontSize: '0.75rem',
          cursor: 'pointer'
        },
        children: [
          jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.72rem', width: 10, flexShrink: 0 }, children: min ? '▸' : '▾' }),
          jsx('span', { children: healthBannerTitle }),
          jsx('span', {
            style: {
              fontSize: '0.66rem',
              fontWeight: 650,
              padding: '1px 7px',
              borderRadius: 999,
              border: `1px solid color-mix(in srgb, ${healthBannerTone} 50%, transparent)`,
              fontVariantNumeric: 'tabular-nums'
            },
            children: healthBannerCountLabel
          })
        ]
      }),
      min
        ? jsx('span', {
            'data-slot': 'loops-health-inline-summary',
            style: {
              flex: 1,
              minWidth: 0,
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              color: C.muted,
              fontSize: '0.72rem'
            },
            children: healthBannerInlineSummary
          })
        : jsxs('div', {
            'data-slot': 'loops-health-alert-list',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: healthAlerts.map((alert, idx) => {
              const isErr = str(alert.severity).toLowerCase() === 'error'
              const toneColor = isErr ? '#ef4444' : '#f59e0b'
              return jsxs('div', {
                'data-slot': 'loops-health-alert-item',
                'data-severity': isErr ? 'error' : 'warn',
                'data-source': str(alert.source || 'system'),
                style: { display: 'flex', alignItems: 'baseline', gap: 7, flexWrap: 'wrap', fontSize: '0.73rem' },
                children: [
                  jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: toneColor, flexShrink: 0, alignSelf: 'center' } }),
                  jsx('strong', { style: { color: toneColor, fontWeight: 650 }, children: str(alert.title || alert.id || 'Health issue') }),
                  alert.detail ? jsx('span', { style: { color: C.muted, wordBreak: 'break-word' }, children: `— ${str(alert.detail)}` }) : null
                ]
              }, str(alert.id || idx))
            })
          })
    ]
  })
}
