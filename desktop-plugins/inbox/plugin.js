// Inbox plugin: static acyclic module; registration remains in plugin.js.

import {
  host,
  TRANSCRIPT_DIRECTIVE_AREA
} from '@hermes/plugin-sdk'

import {
  jsx
} from 'react/jsx-runtime'

import {
  ATTENTION_PATH,
  AURORA_EVENT,
  CHANGED_EVENT,
  ID,
  INBOX_REFRESH_EVENT,
  KEYBINDS_AREA,
  LANE_DECK_PANE_ID,
  LOOPS_PATH,
  LOOPS_POLL_MS,
  NEEDS_YOU_DRAWER_PANE_ID,
  PALETTE_AREA,
  PANES_AREA,
  ROLE_LOG_PATH,
  ROUTES_AREA,
  SIDEBAR_SECTIONS,
  TITLEBAR_CENTER_AREA,
  createStore,
  currentHashPath,
  ensureSingleLeftSidebarPanel,
  healThreeColumnLayoutTree,
  isAuxiliaryDesktopWindow,
  isPortalShellActive,
  itemFor,
  log,
  linkCanonicalStore,
  pollWhileVisible,
  purgeCronTranscriptTailCache,
  str,
  syncInboxSelectionStyle,
  syncLaneLinkedSidebarStyle
} from './aurora-client.js'

import {
  AttentionInboxPage,
  HorizontalMailDrawer,
  LegacySocialCard
} from './asks-list.js'

import {
  LanesSidebarSection,
  TitlebarNavTabs
} from './lanes-sidebar.js'

import {
  LaneDeckRightPane,
  LoopsPage,
  RoleLogWidePage
} from './lane-deck.js'

export default {
  id: ID,
  name: 'Inbox',
  description: 'Unified Attention Inbox, Three-Column Lane Deck, and Repo & Campaign Loops.',
  register(ctx) {
    const store = createStore(ctx)
    if (typeof window !== 'undefined') window.__inbox?.disposeCanonical?.()
    const facade = { store, refresh: store.refresh }
    if (typeof window !== 'undefined') window.__inbox = facade
    ensureSingleLeftSidebarPanel()
    purgeCronTranscriptTailCache()
    healThreeColumnLayoutTree()
    syncInboxSelectionStyle(true)
    ctx.onDispose?.(() => syncInboxSelectionStyle(false))
    ctx.onDispose?.(() => store.dispose())
    void store.refresh()
    // Defer initial loops fetch slightly so PROJECTS and Inbox hydrate first without contention.
    const bootLoopsTimer = setTimeout(() => { void store.fetchLoops({ silent: true }) }, currentHashPath() === LOOPS_PATH ? 0 : 800)
    ctx.onDispose?.(() => clearTimeout(bootLoopsTimer))
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const offChanged = typeof subscribe === 'function' ? subscribe(CHANGED_EVENT, store.onChanged) : null
    if (typeof offChanged === 'function') ctx.onDispose?.(offChanged)
    const offCanonical = linkCanonicalStore(store, { subscribe,
      setInterval: (fn, ms) => ctx.setInterval(fn, ms),
      clearInterval: off => { if (typeof off === 'function') off() } })
    facade.disposeCanonical = offCanonical
    ctx.onDispose?.(offCanonical)
    const offAurora = typeof subscribe === 'function' ? subscribe(AURORA_EVENT, store.onAuroraChanged) : null
    if (typeof offAurora === 'function') ctx.onDispose?.(offAurora)
    const offGateway = typeof subscribe === 'function' ? subscribe('*', store.onGatewayEvent) : null
    if (typeof offGateway === 'function') ctx.onDispose?.(offGateway)
    let loopsOffRouteTicks = 0

    pollWhileVisible(
      ctx,
      () => {
        const deckActive = Boolean(store.$laneDeckOpen.get() && !store.$laneDeckAutoHidden.get())
        if (currentHashPath() === LOOPS_PATH || deckActive) {
          loopsOffRouteTicks = 0
          // Fleet capacity expires after 30s, so while it is on screen it polls on its own cadence, not the Aurora-gated Loops one.
          void store.refreshFleet?.(store.selectedLoopsGateway?.())
          if (!store.shouldPollLoops()) return
          void store.fetchLoops({ silent: true })
          const selLane = str(store.$selectedLoopLane.get() || '').trim()
          if (deckActive && selLane) void store.fetchLoopView(selLane, { silent: true, coalesce: true })
          return
        }
        loopsOffRouteTicks = (loopsOffRouteTicks + 1) % 3
        if (loopsOffRouteTicks === 0 && store.shouldPollLoops()) void store.fetchLoops({ silent: true })
      },
      LOOPS_POLL_MS,
      () => {
        void store.fetchLoops({ silent: true })
        const selLane = str(store.$selectedLoopLane.get() || '').trim()
        if (selLane) void store.fetchLoopView(selLane, { silent: true })
      }
    )
    // Focusing a message (from any door) marks it read, syncs hash route state, and scopes the Right-Column Lane Deck.
    const unsub = host.state.focusedStoredSessionId?.listen?.(sid => {
      store.syncRouteState()
      store.markRead(itemFor(store.$items.get(), sid))
      store.syncFocusedSessionLane(sid)
    })
    if (unsub) ctx.onDispose?.(unsub)
    // ⌘⇧A: archive + next inbox message (fork core; older cores archive via core).
    ctx.registerArchiveHotkeyHandler?.(store.archiveHotkey)
    // Sync route state on hash / history navigation.
    if (typeof window !== 'undefined') {
      const onRouteChange = () => store.syncRouteState()
      if (typeof ctx.addEventListener === 'function') {
        ctx.addEventListener(window, 'hashchange', onRouteChange)
        ctx.addEventListener(window, 'popstate', onRouteChange)
      } else if (window.location && typeof window.addEventListener === 'function') {
        if (window.__inboxHashChange) {
          window.removeEventListener('hashchange', window.__inboxHashChange)
          window.removeEventListener('popstate', window.__inboxHashChange)
        }
        window.__inboxHashChange = onRouteChange
        window.addEventListener('hashchange', onRouteChange)
        window.addEventListener('popstate', onRouteChange)
        ctx.onDispose?.(() => {
          window.removeEventListener('hashchange', onRouteChange)
          window.removeEventListener('popstate', onRouteChange)
          if (window.__inboxHashChange === onRouteChange) window.__inboxHashChange = null
        })
      }
      store.syncRouteState()
    }
    // Cross-plugin recall refresh (`hermes-inbox-refresh` from `vetter`).
    if (typeof window !== 'undefined' && window.addEventListener) {
      if (window.__inboxRefresh) window.removeEventListener(INBOX_REFRESH_EVENT, window.__inboxRefresh)
      const onInboxRefresh = ev => {
        if (ev && ev.__alreadyRefreshed) return
        void store.refresh()
      }
      window.__inboxRefresh = onInboxRefresh
      window.addEventListener(INBOX_REFRESH_EVENT, onInboxRefresh)
      ctx.onDispose?.(() => {
        window.removeEventListener(INBOX_REFRESH_EVENT, onInboxRefresh)
        if (window.__inboxRefresh === onInboxRefresh) window.__inboxRefresh = null
      })
    }
    ctx.register({ id: 'nav-tabs', area: TITLEBAR_CENTER_AREA, order: 5, render: () => jsx(TitlebarNavTabs, { store }) })
    ctx.register({ id: 'lanes-section', area: SIDEBAR_SECTIONS, order: 5, render: () => jsx(LanesSidebarSection, { store }) })

    const isLaneDeckVisible = () => {
      if (isAuxiliaryDesktopWindow() || isPortalShellActive()) return false
      if (!store.$laneDeckOpen.get() || store.$laneDeckAutoHidden.get()) return false
      const curPath = store.$currentRoutePath.get() || currentHashPath()
      if (store.$onLoopsRoute.get() || curPath === LOOPS_PATH) return false
      return store.knownLaneSpecs().length > 0 || Boolean(store.$selectedLoopLane.get())
    }

    if (typeof window !== 'undefined') {
      window.__hermesLaneDeckCoversSession = (sessionId, connectionId = '') => {
        if (!isLaneDeckVisible() || store.$laneDeckMode.get() !== 'detail') return false
        const sid = str(sessionId).trim()
        if (!sid || !store.focusedSessionMatchesLoopsGateway(connectionId)) return false
        const matchedLane = store.matchLaneForSessionId(sid)
        return Boolean(matchedLane && matchedLane === store.$selectedLoopLane.get())
      }
      ctx.onDispose?.(() => {
        delete window.__hermesLaneDeckCoversSession
      })
    }

    let unregisterLaneDeckPane = null
    const syncLaneDeckPane = () => {
      const showDeck = isLaneDeckVisible()
      if (!showDeck) {
        if (typeof unregisterLaneDeckPane === 'function') {
          unregisterLaneDeckPane()
          unregisterLaneDeckPane = null
        }
        return
      }
      if (unregisterLaneDeckPane) return
      const dispose = ctx.register({
        id: 'lane-deck',
        area: PANES_AREA,
        title: 'Lane Deck',
        data: {
          id: LANE_DECK_PANE_ID,
          title: 'Lane Deck',
          tabTitle: () => 'Lane Deck',
          tabTitleText: () => 'Lane Deck',
          placement: 'main',
          dock: { pane: 'workspace', pos: 'right' },
          width: '480px',
          minWidth: '360px',
          maxWidth: '720px',
          headerVeto: true,
          collapsible: true,
          hideOnly: true
        },
        render: () => jsx(LaneDeckRightPane, { store })
      })
      unregisterLaneDeckPane = typeof dispose === 'function' ? dispose : () => {}
      host.undismissPane?.(LANE_DECK_PANE_ID)
      host.revealPane?.(LANE_DECK_PANE_ID)
    }

    let unregisterDrawerPane = null
    let registeredDrawerHeight = null
    const syncDrawerPane = () => {
      const count = (store.$attention.get() || []).length
      const collapsed = Boolean(store.$drawerCollapsed.get())
      const curPath = store.$currentRoutePath.get() || currentHashPath()
      const focusedSid = str(host.state.focusedStoredSessionId?.get?.() || '').trim()
      const focusedMatchesSelectedLane = !focusedSid
        || store.$laneDeckWaitingScope.get() === 'all'
        || store.matchLaneForSessionId(focusedSid) === store.$selectedLoopLane.get()
      const onChatWithLaneDeck = isLaneDeckVisible()
        && store.$laneDeckMode.get() === 'detail'
        && focusedMatchesSelectedLane
        && !store.$onAttentionRoute.get()
        && curPath !== ATTENTION_PATH
        && !store.$onLoopsRoute.get()
        && curPath !== LOOPS_PATH
      // Suppress the 178px automated top drawer above pure human chat when the Right-Column Lane Deck covers that lane chat
      const shouldShow = count > 0 && !onChatWithLaneDeck
      const nextHeight = collapsed ? '30px' : '178px'
      if (!shouldShow) {
        if (typeof unregisterDrawerPane === 'function') {
          unregisterDrawerPane()
          unregisterDrawerPane = null
          registeredDrawerHeight = null
        }
        return
      }
      if (unregisterDrawerPane && registeredDrawerHeight === nextHeight) return
      if (typeof unregisterDrawerPane === 'function') {
        unregisterDrawerPane()
        unregisterDrawerPane = null
      }
      const dispose = ctx.register({
        id: 'needs-you-drawer',
        area: PANES_AREA,
        title: 'Needs You',
        data: {
          id: NEEDS_YOU_DRAWER_PANE_ID,
          title: 'Needs You',
          tabTitle: () => 'Needs You',
          tabTitleText: () => 'Needs You',
          placement: 'main',
          dock: { pane: 'workspace', pos: 'top' },
          height: nextHeight,
          ...(collapsed ? { minHeight: '30px', maxHeight: '30px' } : {}),
          headerVeto: true,
          collapsible: true,
          hideOnly: true
        },
        render: () => jsx(HorizontalMailDrawer, { store })
      })
      unregisterDrawerPane = typeof dispose === 'function' ? dispose : () => {}
      registeredDrawerHeight = nextHeight
      host.undismissPane?.(NEEDS_YOU_DRAWER_PANE_ID)
      host.revealPane?.(NEEDS_YOU_DRAWER_PANE_ID)
    }

    const syncAllPanes = () => {
      syncLaneDeckPane()
      syncDrawerPane()
      const laneNames = store.knownLaneSpecs().flatMap(s => [s.lane, s.title]).filter(Boolean)
      syncLaneLinkedSidebarStyle(store.$laneSessionsByLane.get(), laneNames, true)
      store.emitLaneDeckChanged()
    }
    syncAllPanes()
    const paneListeners = [
      store.$drawerCollapsed.listen?.(syncAllPanes),
      store.$attention.listen?.(syncAllPanes),
      store.$laneDeckOpen.listen?.(syncAllPanes),
      store.$laneDeckAutoHidden.listen?.(syncAllPanes),
      store.$laneDeckMode.listen?.(syncAllPanes),
      store.$laneDeckWaitingScope.listen?.(syncAllPanes),
      store.$laneSessionsByLane.listen?.(syncAllPanes),
      store.$loopsData.listen?.(syncAllPanes),
      store.$selectedLoopLane.listen?.(syncAllPanes),
      store.$onLoopsRoute.listen?.(syncAllPanes),
      store.$onAttentionRoute.listen?.(syncAllPanes),
      store.$currentRoutePath.listen?.(syncAllPanes),
      host.state.focusedStoredSessionId?.listen?.(syncAllPanes)
    ]
    ctx.onDispose?.(() => {
      for (const off of paneListeners) off?.()
      syncLaneLinkedSidebarStyle(null, [], false)
      if (typeof unregisterLaneDeckPane === 'function') {
        unregisterLaneDeckPane()
        unregisterLaneDeckPane = null
      }
      if (typeof unregisterDrawerPane === 'function') {
        unregisterDrawerPane()
        unregisterDrawerPane = null
        registeredDrawerHeight = null
      }
    })
    ctx.register({ id: 'attention-page', area: ROUTES_AREA, data: { path: ATTENTION_PATH }, render: () => jsx(AttentionInboxPage, { store }) })
    ctx.register({ id: 'loops-page', area: ROUTES_AREA, data: { path: LOOPS_PATH }, render: () => jsx(LoopsPage, { store }) })
    ctx.register({ id: 'role-log-page', area: ROUTES_AREA, data: { path: ROLE_LOG_PATH }, render: () => jsx(RoleLogWidePage, { store }) })
    const openAttention = () => store.openInboxTab()
    const openLoops = () => store.openLoopsPortfolio()
    const toggleDeck = () => store.toggleLaneDeck()
    ctx.register({
      id: 'open-attention',
      area: PALETTE_AREA,
      data: { id: 'inbox.openAttention', action: 'inbox.openAttention', title: 'Open Attention Inbox', label: 'Open Attention Inbox', handler: openAttention, onSelect: openAttention, run: openAttention }
    })
    ctx.register({
      id: 'open-loops',
      area: PALETTE_AREA,
      data: { id: 'inbox.openLoops', action: 'inbox.openLoops', title: 'Open Repo & Campaign Loops', label: 'Open Repo & Campaign Loops', handler: openLoops, onSelect: openLoops, run: openLoops }
    })
    ctx.register({
      id: 'toggle-lane-deck',
      area: PALETTE_AREA,
      data: { id: 'inbox.toggleLaneDeck', action: 'inbox.toggleLaneDeck', title: 'Toggle Right-Column Lane Deck', label: 'Toggle Right-Column Lane Deck', handler: toggleDeck, onSelect: toggleDeck, run: toggleDeck }
    })
    ctx.register({
      id: 'keybind-attention',
      area: KEYBINDS_AREA,
      data: { id: 'inbox.openAttention', label: 'Open Attention Inbox', defaultBinding: 'Mod+Shift+I', defaults: ['mod+shift+i'], category: 'navigation', handler: openAttention, run: openAttention }
    })
    ctx.register({
      id: 'keybind-loops',
      area: KEYBINDS_AREA,
      data: { id: 'inbox.openLoops', label: 'Open Repo & Campaign Loops', defaultBinding: 'Mod+Shift+L', defaults: ['mod+shift+l'], category: 'navigation', handler: openLoops, run: openLoops }
    })
    if (TRANSCRIPT_DIRECTIVE_AREA) {
      ctx.register({ id: 'social-card', area: TRANSCRIPT_DIRECTIVE_AREA, data: { name: 'social-card', render: props => jsx(LegacySocialCard, { ctx, ...props }) } })
    }
    // Cold-boot default view: open Attention Inbox in the middle pane while keeping left Sessions sidebar open.
    if (!isAuxiliaryDesktopWindow() && typeof window !== 'undefined' && !window.__hermesInboxBootRouted) {
      window.__hermesInboxBootRouted = true
      const initialPath = currentHashPath()
      if (initialPath === '' || initialPath === '/') {
        host.navigate?.(ATTENTION_PATH)
      }
    }
    log('registered')
  }
}

export {
  CHANGED_EVENT,
  AURORA_EVENT,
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
  normalizeLoopSpecs,
  CATEGORIES,
  INBOX_STYLE_ATTR,
  INBOX_REFRESH_EVENT,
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
  syncLaneLinkedSidebarStyle,
  pollWhileVisible,
  toUnixSec,
  ago,
  posterShort,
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
  itemFor,
  nextItemAfter,
  barActions,
  actionKeyDigit,
  selectElementText,
  selectAttentionStageText,
  onScopedSelectAllKeyDown,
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
  isBoilerplateIfSkipped,
  buildAttentionItems,
  categoryCounts,
  isTransientGatewayError,
  extractCardVettingInfo,
  discussTargetKey,
  discussScopeKey,
  createStore,
  isWeeklyDraftsItem,
  fmtLaneTokensPerMin,
  buildSidebarLaneRows,
  ROLE_POLICY_PRESETS,
  ROLE_POLICY_DIALS,
  normalizeRolePolicyPresets,
  resolveRolePolicyState,
  isHumanConcurrencyPin,
  parseConcurrencyRestoreCap,
  isLaneMainCiRed,
  describeConcurrencyAttribution,
  LANE_DECK_SECTION_IDS,
  LANE_DECK_SECTION_DEFAULTS,
  normalizeLaneDeckSections
} from './aurora-client.js'

export {
  hintAria,
  SocialCardView,
  LegacySocialCard,
  parseWeeklyDrafts,
  buildWeeklyDecisionsInput,
  resolveWeeklyBatchSubmit,
  AttentionQueueRow,
  AttentionDiscussSection,
  AttentionCardDetail,
  AttentionUndoToast,
  AttentionInboxPage,
  CardVettingBadge,
  AttentionLoopProvenance,
  HorizontalMailDrawer
} from './asks-list.js'

export {
  TitlebarNavTabs,
  LANES_GRID_COLS,
  LanesSidebarSection
} from './lanes-sidebar.js'

export {
  ROLE_COLOR_MAP,
  roleColor,
  summarizeLaneGuardian,
  LaneGuardianPill,
  LaneGuardianPanel,
  RolePolicyControlBar,
  RoleRoiStrip,
  filterBurnSeriesByWindow,
  waitingGraphBadge,
  WaitingGraphBadge,
  LoopsPage,
  CANONICAL_DECK_ROLES,
  buildLaneMilestoneRows,
  buildLaneInFlightRows,
  isLoopCardActivelyRunning,
  RoleLogWidePage,
  LaneDeckRightPane
} from './lane-deck.js'
