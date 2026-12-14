// Public client exports and per-store composition.
import { atom } from '@hermes/plugin-sdk'
export { linkCanonicalStore } from './client-canonical-store.js'
import { str } from './client-shared.js'
import { currentHashPath } from './client-desktop-layout.js'
import { createAttentionState } from './client-attention-state.js'
import { createFeedStore } from './client-feed-store.js'
import { createAuroraInvalidation } from './client-aurora-invalidation.js'
export { AURORA_EVENT } from './client-aurora-invalidation.js'
import { createNavigation } from './client-navigation.js'
import { createLoopReads } from './client-loop-reads.js'
import { createFleetReader, EMPTY_FLEET } from './client-fleet-projection.js'
import { createLaneSessions } from './client-lane-sessions.js'
import { createLoopWork } from './client-loop-work.js'
import { createLaneNavigation } from './client-lane-navigation.js'
import { createLaneControls } from './client-lane-controls.js'
import { createLoopGuardian } from './client-loop-guardian.js'
import { createRoleLogs } from './client-role-logs.js'
import { createPromptSubmission } from './client-prompt-submission.js'
import { createCardStore } from './client-card-store.js'
import { createDiscussionStore } from './client-discussion-store.js'
import { createAskDecisions } from './client-ask-decisions.js'
import { createVettingStore } from './client-vetting-store.js'
import { normalizeLaneDeckSections } from './client-lane-model.js'
import { createLaneOrganization } from './client-lane-order.js'

export {
  ID,
  POLL_MS,
  LOOPS_POLL_MS,
  CHANGED_EVENT,
  SESSION_PANEL_CHANGED_EVENT,
  ROUTES_AREA,
  TITLEBAR_CENTER_AREA,
  SIDEBAR_SECTIONS,
  PANES_AREA,
  PALETTE_AREA,
  KEYBINDS_AREA,
  ATTENTION_PATH,
  LOOPS_PATH,
  ROLE_LOG_PATH,
  NEEDS_YOU_DRAWER_PANE_ID,
  LANE_DECK_PANE_ID,
  SESSIONS_PANE_ID,
  BOTS_PANE_ID,
  SINGLE_LEFT_PANEL_KEY,
  THREE_COL_LAYOUT_HEALED_KEY,
  LANE_DECK_CHANGED_EVENT,
  FALLBACK_BOOL_ATOM,
  EMPTY_LOOPS_ATOM,
  LOCAL,
  CATEGORIES,
  INBOX_STYLE_ATTR,
  INBOX_REFRESH_EVENT,
  str,
  firstLine,
  log,
  toUnixSec,
  ago,
  posterShort,
  BTN,
  ACCENT,
  C
} from './client-shared.js'
export {
  normalizeLoopSpecs,
  fmtLaneTokensPerMin,
  buildSidebarLaneRows,
  LANE_DECK_SECTION_IDS,
  LANE_DECK_SECTION_DEFAULTS,
  normalizeLaneDeckSections
} from './client-lane-model.js'
export {
  INBOX_SELECTION_CSS,
  currentHashPath,
  isAuxiliaryDesktopWindow,
  isPortalShellActive,
  ensureSingleLeftSidebarPanel,
  purgeCronTranscriptTailCache,
  healThreeColumnLayoutTree,
  syncStyleTag,
  syncInboxSelectionStyle,
  LANE_SESSIONS_STYLE_ATTR,
  buildLaneLinkedSidebarCss,
  syncLaneLinkedSidebarStyle
} from './client-desktop-layout.js'
export {
  pollWhileVisible,
  mergeItems,
  askDedupeKey,
  fmtStaleAge,
  isAuroraAsk,
  pruneStaleAuroraAsks,
  mergeAsks,
  mergeSocialSessions,
  routeFor,
  restOpts,
  itemPath,
  uuid,
  patchSessionFenced,
  routedGateway,
  gatewayIds
} from './client-feeds.js'
export {
  itemFor,
  nextItemAfter,
  ARCHIVE,
  JUNK,
  IS_MAC,
  barActions,
  actionKeyDigit,
  isEditable,
  hasSelectionWithin,
  selectElementText,
  selectAttentionStageText,
  onScopedSelectAllKeyDown,
  isInteractiveTarget,
  recommendedInboxAction,
  keyCharAllowed,
  inputDefault,
  optionKeyDigit,
  charCount,
  counterText,
  parseThread,
  safeUrl,
  foldTurns,
  optionOfAction,
  socialOptions,
  selectedOption,
  socialBarActions,
  parseSources,
  kindLabel,
  isSocialItem,
  isLiveSocialPublishAction,
  isWeeklyDraftsItem
} from './client-card-actions.js'
export {
  isBoilerplateIfSkipped,
  buildAttentionItems,
  categoryCounts
} from './client-attention-model.js'
export {
  isTransientGatewayError
} from './client-prompt-submission.js'
export {
  extractCardVettingInfo
} from './client-vetting-store.js'
export {
  discussTargetKey,
  discussScopeKey
} from './client-discussion-keys.js'
export {
  parseMaxCap,
  ROLE_POLICY_PRESETS,
  ROLE_POLICY_DIALS,
  DEFAULT_ROLE_POLICY_DIALS,
  normalizeRolePolicyPresets,
  matchRolePolicyPreset,
  resolveRolePolicyState,
  isHumanConcurrencyPin,
  parseConcurrencyRestoreCap,
  isLaneMainCiRed,
  describeConcurrencyAttribution
} from './client-role-policy.js'

export function createStore(ctx) {
  const laneOrganization = createLaneOrganization(ctx)
  const $items = atom([])
  const $asks = atom([])
  const $socialSessions = atom([])
  const $attention = atom([])
  const $selectedUid = atom(null)
  const $category = atom('all')
  const $peekCache = atom({})
  const $peekLoading = atom({})
  const $nuanceDraft = atom(null)
  const $verifying = atom({})
  const $asksHealthy = atom({})
  const $asksMeta = atom({ stale: false, lastSyncedAt: 0, gateway: '', reason: '' })
  const $undoQueue = atom([])

  // Per-card inline discussion state
  const $discussionsByGw = atom({}) // { [gateway]: { [targetKey]: sessionId } }
  const $discussOpen = atom({}) // { [uid]: boolean }
  const $discussThreads = atom({}) // { [scopeKey]: { sessionId, runtimeId, loaded, loading, running, streamingText, activeTool, error, messages } }
  const $discussDrafts = atom({}) // { [uid]: string }
  const $resolvedInDiscuss = atom({}) // { [uid]: entry }
  const $onAttentionRoute = atom(false)
  const $onLoopsRoute = atom(false)
  const $onRoleLogRoute = atom(false)
  const $currentRoutePath = atom(currentHashPath())
  const $lastSessionRoute = atom('/')

  // Horizontal Mail Top-Drawer state (starts collapsed on boot; auto-expands when items arrive)
  const $drawerCollapsed = atom(true)

  // Sidebar Lanes section state (persisted open/collapsed)
  const $lanesOpen = atom(ctx.storage?.get?.('lanesOpen', true) ?? true)
  const savedLanesHeight = ctx.storage?.get?.('lanesHeight', 288)
  const $lanesHeight = atom(typeof savedLanesHeight === 'number' && Number.isFinite(savedLanesHeight) && savedLanesHeight >= 0 ? savedLanesHeight : 288)
  const setLanesHeight = height => {
    if (typeof height !== 'number' || !Number.isFinite(height) || height < 0) return
    $lanesHeight.set(height)
    ctx.storage?.set?.('lanesHeight', height)
  }

  // Three-Column Right-Pane Lane Deck state
  const $laneDeckOpen = atom(ctx.storage?.get?.('laneDeckOpen', true) ?? true)
  const $laneDeckAutoHidden = atom(false)
  const $laneDeckMode = atom('detail') // 'detail' | 'portfolio'
  // Right-pane sections are independent collapsible panels (no tabs). Burndown open by default.
  const $laneDeckSections = atom(normalizeLaneDeckSections(ctx.storage?.get?.('laneDeckSections', null)))
  const $throttleDrawerOpen = atom(false)
  const $laneDeckWaitingScope = atom('lane') // 'lane' | 'all'
  const $laneSessionsByLane = atom({})
  const $laneSessionsHydrated = atom(false)
  const $nonLaneSessionIds = atom({})
  const $roleLogInspector = atom(null)
  const $localRoleOverrides = atom({})
  const $localThrottleOverrides = atom({})

  // Unified Repo & Campaign Loops state (single-segment /loops route)
  const $loopsData = atom({ available: false, cp_available: false, window: '7d', loops: [], workers: [], role_mix: null, factory_share: null, project_role_mixes: [], role_policy_presets: null, rolePolicyPresets: null, lanes_without_loop: [], aurora_lanes: {}, unconfigured_repos: [], system_health: null })
  const $loopsFleet = atom(EMPTY_FLEET)
  const $loopsWindow = atom('7d') // '1h' | '1d' | '7d' | '30d'
  const $loopsGateway = atom('')
  const $lanePolicies = atom({})
  const $loopsLoading = atom(false)
  const $loopsError = atom('')
  const $loopsMode = atom('portfolio') // 'portfolio' | 'detail' | 'setup'
  const $selectedLoopLane = atom(null)
  const $selectedLoopCampaign = atom(null)
  const $selectedLoopTab = atom('progress') // 'progress' | 'dag' | 'kaizen' | 'explorer' | 'roles'
  const $selectedDagKey = atom(null)
  const $explorerGroupFilter = atom('all')
  const $setupRepoPath = atom('')
  const $loopViewByLane = atom({})
  const $loopViewLoading = atom(false)
  const $loopViewError = atom('')
  const $loopViewErrorByLane = atom({})
  const $loopActionBusy = atom('')
  const $decidedSpecFiles = atom({})
  const $expandedIdeaDetails = atom({})
  const $expandedLaneMilestones = atom({})
  const $unstackedDagLanes = atom({})
  const $unstackedCompletedMilestones = atom({})
  const $unstackedMilestoneDoneCards = atom({})
  const $setupPreview = atom(null)
  const $setupPreviewLoading = atom(false)
  const $setupPreviewError = atom('')

  const $busy = atom('')
  const $selected = atom({})

  // Per-card vetting badge cache
  const $cardVettingCache = atom({})
  const $cardVettingExpanded = atom({})

  const hiddenUndoUids = new Set()
  const localRiffs = new Map() // session_id -> { drafting, riff_count, last_riff_prompt, baseUpdatedAt }

  // The accessors resolve dependencies between factories when actions run.
  const {
    advanceSelectionFrom,
    dismissResolvedEntry,
    openInAttention,
    selectFromDrawer,
    setCategory,
    setDrawerCollapsed,
    syncAttention
  } = createAttentionState({
    localRiffs,
    $items,
    $asks,
    $socialSessions,
    $attention,
    $selectedUid,
    $asksHealthy,
    $discussThreads,
    $resolvedInDiscuss,
    $drawerCollapsed,
    hiddenUndoUids,
    $category
  })

  const {
    clearFeedTimer,
    getReadGeneration,
    markRead,
    onChanged,
    onPanelChanged,
    onShow: showFeed,
    pendingAskDismissals,
    refresh,
    refreshCommitted,
    refreshGateway
  } = createFeedStore({
    $items,
    $asks,
    $socialSessions,
    $asksHealthy,
    ctx,
    $asksMeta,
    $discussionsByGw
  })

  const {
    open,
    openCardWorkingSession,
    openInboxTab,
    openWorkingSession,
    setOnAttentionRoute,
    setOnLoopsRoute,
    syncRouteState
  } = createNavigation({
    $lastSessionRoute,
    $onLoopsRoute,
    $currentRoutePath,
    $onAttentionRoute,
    $onRoleLogRoute,
    $attention,
    setDrawerCollapsed,
    markRead,
    ctx,
    $loopsGateway
  })

  const refreshFleet = createFleetReader(ctx, $loopsFleet)

  const {
    acknowledgeLaneControl,
    beginLaneControl,
    fetchLoopView,
    fetchLoops,
    laneWriteTokens,
    loopsRestOpts,
    matchLoopForEntry,
    setLoopsWindow,
    updateLoopGovernor,
    selectedLoopsGateway
  } = createLoopReads({
    $loopsGateway,
    $loopsData,
    $loopViewByLane,
    ctx,
    $asks,
    $loopsWindow,
    $loopsLoading,
    $loopsError,
    refreshGateway,
    $loopViewLoading,
    $loopViewError,
    $loopViewErrorByLane,
    $selectedLoopCampaign,
    $loopActionBusy
  }, {
    get hydrateThreeColumnAfterLoops() { return hydrateThreeColumnAfterLoops },
    refreshFleet
  })

  const {
    cachedCanonicalLaneSessionId,
    callDesktopCoreApi,
    discussInLaneChat,
    emitLaneDeckChanged,
    fetchLaneSessions,
    focusedSessionMatchesLoopsGateway,
    knownLaneSpecs,
    matchLaneForSessionId,
    openLaneHumanSession,
    resolvePrimaryLaneSessionId,
    resolveUnknownSessionLane
  } = createLaneSessions({
    ctx,
    $loopsGateway,
    $loopsData,
    $laneSessionsByLane,
    $laneSessionsHydrated,
    $nonLaneSessionIds,
    $laneDeckAutoHidden,
    $laneDeckMode,
    $selectedLoopLane,
    fetchLoopView,
    $lastSessionRoute,
    loopsRestOpts,
    matchLoopForEntry
  })

  const {
    clearSpecRefreshes,
    disableSpecRefresh,
    previewLoopBootstrap,
    runLoopBootstrap,
    runLoopDoctor,
    submitLoopIdea,
    submitSpecDecision,
    toggleCompletedMilestonesStack,
    toggleDagDoneStack,
    toggleIdeaDetails,
    toggleLaneMilestone,
    toggleMilestoneDoneCards
  } = createLoopWork({
    ctx,
    $setupPreview,
    $setupPreviewLoading,
    $setupPreviewError,
    loopsRestOpts,
    $loopActionBusy,
    fetchLoops,
    $selectedLoopCampaign,
    fetchLoopView,
    $decidedSpecFiles,
    $selectedLoopLane,
    $expandedIdeaDetails,
    $expandedLaneMilestones,
    $unstackedDagLanes,
    $unstackedCompletedMilestones,
    $unstackedMilestoneDoneCards
  }, {
    get openLoopsPortfolio() { return openLoopsPortfolio },
    get openLoopDetail() { return openLoopDetail }
  })

  const {
    hydrateThreeColumnAfterLoops,
    openLaneDeckPortfolio,
    openLoopDetail,
    openLoopSetup,
    openLoopsPortfolio,
    selectSidebarLane,
    setLaneDeckOpen,
    setLaneDeckSection,
    setLanesOpen,
    syncFocusedSessionLane,
    toggleLaneDeck,
    toggleLaneDeckSection,
    toggleLanesOpen
  } = createLaneNavigation({
    ctx,
    $lanesOpen,
    $laneDeckSections,
    $loopsMode,
    $selectedDagKey,
    fetchLoops,
    $selectedLoopLane,
    $selectedLoopCampaign,
    $selectedLoopTab,
    $explorerGroupFilter,
    fetchLoopView,
    $setupRepoPath,
    $setupPreview,
    $setupPreviewError,
    previewLoopBootstrap,
    $laneDeckAutoHidden,
    $laneDeckMode,
    $laneSessionsHydrated,
    $nonLaneSessionIds,
    emitLaneDeckChanged,
    knownLaneSpecs,
    focusedSessionMatchesLoopsGateway,
    matchLaneForSessionId,
    resolveUnknownSessionLane,
    $attention,
    $asksHealthy,
    $loopsData,
    $loopsGateway,
    $loopViewByLane,
    fetchLaneSessions,
    matchLoopForEntry,
    $laneDeckOpen,
    $lastSessionRoute,
    $laneSessionsByLane,
    cachedCanonicalLaneSessionId,
    openLaneHumanSession,
    resolvePrimaryLaneSessionId
  })

  const {
    setLaneRoleFrequency,
    setLaneThrottle,
    fetchLanePolicy,
    updateLaneRolePolicy
  } = createLaneControls({
    $lanePolicies,
    $loopsGateway,
    selectedLoopsGateway,
    ctx,
    $localRoleOverrides,
    $loopsData,
    $selectedLoopLane,
    $selectedLoopCampaign,
    $loopViewByLane,
    $loopActionBusy,
    fetchLoops,
    fetchLoopView,
    $localThrottleOverrides,
    laneWriteTokens,
    beginLaneControl,
    acknowledgeLaneControl
  })

  const {
    applyGuardianSuggestion,
    dismissGuardianSuggestion,
    triggerLaneGuardian,
    updateLaneGuardian
  } = createLoopGuardian({
    $loopsData,
    $loopViewByLane,
    $selectedLoopLane,
    $selectedLoopCampaign,
    fetchLoops,
    fetchLoopView,
    ctx,
    $loopActionBusy,
    loopsRestOpts
  })

  const {
    closeRoleSessionLogs,
    openRoleLogWide,
    openRoleSessionLogs,
    returnFromRoleLogToChat,
    selectRoleSessionRun,
    triggerLaneRole
  } = createRoleLogs({
    ctx,
    $selectedLoopCampaign,
    $loopActionBusy,
    loopsRestOpts,
    fetchLoops,
    fetchLoopView,
    triggerLaneGuardian,
    runLoopDoctor,
    callDesktopCoreApi,
    setLaneDeckSection,
    $roleLogInspector,
    $selectedLoopLane,
    $loopViewByLane,
    $lastSessionRoute,
    $laneSessionsByLane,
    resolvePrimaryLaneSessionId,
    openLaneHumanSession
  })

  const { releaseRetainedSessions, submitSessionPrompt, withGatewayRetry } = createPromptSubmission({ ctx })

  const {
    accept,
    act,
    archive,
    archiveHotkey,
    clearUndoTimers,
    fetchPeek,
    flushPublishNow,
    openInlineInput,
    peekKeyFor,
    riffItem,
    runAttentionAction,
    schedulePublishWithUndo,
    select,
    undoPublish
  } = createCardStore({
    ctx,
    $items,
    $busy,
    refresh: refreshCommitted,
    submitSessionPrompt,
    open,
    localRiffs,
    $socialSessions,
    $selectedUid,
    $nuanceDraft,
    $undoQueue,
    hiddenUndoUids,
    syncAttention,
    advanceSelectionFrom,
    $peekCache,
    $peekLoading,
    $selected
  }, {
    get openDiscuss() { return openDiscuss }
  })

  const {
    clearDiscussionTracking,
    fetchDiscuss,
    knownDiscussSessionId,
    onGatewayEvent,
    openDiscuss,
    openDiscussSession,
    sendDiscussMessage,
    setDiscussDraft,
    stopDiscussTurn,
    toggleDiscuss
  } = createDiscussionStore({
    $discussionsByGw,
    $discussThreads,
    $peekCache,
    $cardVettingCache,
    peekKeyFor,
    ctx,
    $attention,
    accept,
    act,
    riffItem,
    refresh,
    submitSessionPrompt,
    $discussDrafts,
    $discussOpen,
    withGatewayRetry
  })

  const {
    clearVerifyTimers,
    decideAsk,
    startVerifyAsk,
    stopVerifyAsk,
    unblockAskNow
  } = createAskDecisions({
    $verifying,
    $asks,
    $nuanceDraft,
    $laneDeckOpen,
    $selectedLoopLane,
    $busy,
    advanceSelectionFrom,
    getReadGeneration,
    pendingAskDismissals,
    refresh: refreshCommitted,
    fetchLoopView,
    ctx,
    openDiscuss,
    $asksHealthy,
    openWorkingSession
  })

  const { fetchCardVetting, toggleCardVettingExpanded } = createVettingStore({ ctx, $cardVettingCache, $cardVettingExpanded })

  const auroraInvalidation = createAuroraInvalidation({
    refresh, fetchLoops, fetchLoopView,
    loopsGateway: () => $loopsGateway.get(),
    selectedLane: () => str($selectedLoopLane.get()).trim(),
    selectedCampaign: () => $selectedLoopCampaign.get()
  })
  const onShow = () => {
    auroraInvalidation.onShow()
    return showFeed()
  }

  const dispose = () => {
    auroraInvalidation.dispose()
    disableSpecRefresh()
    clearFeedTimer()
    clearUndoTimers()
    clearVerifyTimers()
    clearDiscussionTracking()
    clearSpecRefreshes()
    releaseRetainedSessions()
  }

  return {
    ...laneOrganization,
    $items,
    $asks,
    $asksHealthy,
    $asksMeta,
    $socialSessions,
    $attention,
    $selectedUid,
    $category,
    $peekCache,
    $peekLoading,
    $nuanceDraft,
    $verifying,
    $undoQueue,
    $discussionsByGw,
    $discussOpen,
    $discussThreads,
    $discussDrafts,
    $resolvedInDiscuss,
    $onAttentionRoute,
    $onLoopsRoute,
    $onRoleLogRoute,
    $currentRoutePath,
    $lastSessionRoute,
    $drawerCollapsed,
    $lanesHeight,
    setLanesHeight,
    $lanesOpen,
    $laneDeckOpen,
    $laneDeckAutoHidden,
    $laneDeckMode,
    $laneDeckSections,
    setLaneDeckSection,
    toggleLaneDeckSection,
    $throttleDrawerOpen,
    $laneDeckWaitingScope,
    $laneSessionsByLane,
    $roleLogInspector,
    $localRoleOverrides,
    $localThrottleOverrides,
    $loopsData,
    $loopsFleet,
    $loopsWindow,
    $loopsGateway,
    $loopsLoading,
    $loopsError,
    $loopsMode,
    $selectedLoopLane,
    $selectedLoopCampaign,
    $selectedLoopTab,
    $selectedDagKey,
    $explorerGroupFilter,
    $setupRepoPath,
    $loopViewByLane,
    $loopViewLoading,
    $loopViewError,
    $loopViewErrorByLane,
    $loopActionBusy,
    $decidedSpecFiles,
    $setupPreview,
    $setupPreviewLoading,
    $setupPreviewError,
    $busy,
    $selected,
    refresh,
    refreshCommitted,
    refreshGateway,
    onChanged,
    onPanelChanged,
    onAuroraChanged: auroraInvalidation.onEvent,
    shouldPollLoops: auroraInvalidation.shouldPollLoops,
    onGatewayEvent,
    onShow,
    open,
    openWorkingSession,
    discussInLaneChat,
    openCardWorkingSession,
    openInAttention,
    openInboxTab,
    setDrawerCollapsed,
    selectFromDrawer,
    setOnLoopsRoute,
    fetchLoops,
    refreshFleet,
    setLoopsWindow,
    fetchLoopView,
    selectedLoopsGateway,
    updateLoopGovernor,
    $lanePolicies,
    fetchLanePolicy,
    updateLaneRolePolicy,
    updateLaneGuardian,
    triggerLaneGuardian,
    applyGuardianSuggestion,
    dismissGuardianSuggestion,
    previewLoopBootstrap,
    runLoopBootstrap,
    submitLoopIdea,
    runLoopDoctor,
    submitSpecDecision,
    $expandedIdeaDetails,
    toggleIdeaDetails,
    $expandedLaneMilestones,
    toggleLaneMilestone,
    $unstackedDagLanes,
    toggleDagDoneStack,
    $unstackedCompletedMilestones,
    toggleCompletedMilestonesStack,
    $unstackedMilestoneDoneCards,
    toggleMilestoneDoneCards,
    openLoopsPortfolio,
    openLoopDetail,
    openLoopSetup,
    fetchLaneSessions,
    knownLaneSpecs,
    focusedSessionMatchesLoopsGateway,
    emitLaneDeckChanged,
    matchLaneForSessionId,
    syncFocusedSessionLane,
    selectSidebarLane,
    openLaneDeckPortfolio,
    openLaneHumanSession,
    setLaneDeckOpen,
    toggleLaneDeck,
    setLaneRoleFrequency,
    setLaneThrottle,
    triggerLaneRole,
    openRoleSessionLogs,
    selectRoleSessionRun,
    closeRoleSessionLogs,
    openRoleLogWide,
    returnFromRoleLogToChat,
    setLanesOpen,
    toggleLanesOpen,
    matchLoopForEntry,
    syncRouteState,
    markRead,
    archive,
    archiveHotkey,
    accept,
    act,
    decideAsk,
    unblockAskNow,
    startVerifyAsk,
    stopVerifyAsk,
    riffItem,
    schedulePublishWithUndo,
    undoPublish,
    flushPublishNow,
    fetchPeek,
    peekKeyFor,
    knownDiscussSessionId,
    fetchDiscuss,
    openDiscuss,
    toggleDiscuss,
    setDiscussDraft,
    sendDiscussMessage,
    stopDiscussTurn,
    openDiscussSession,
    dismissResolvedEntry,
    openInlineInput,
    runAttentionAction,
    setCategory,
    setOnAttentionRoute,
    select,
    $cardVettingCache,
    $cardVettingExpanded,
    fetchCardVetting,
    toggleCardVettingExpanded,
    dispose
  }
}
