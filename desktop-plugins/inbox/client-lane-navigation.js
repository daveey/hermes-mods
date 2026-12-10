import { host } from '@hermes/plugin-sdk'
import { currentHashPath } from './client-desktop-layout.js'
import { LANE_DECK_SECTION_IDS, buildSidebarLaneRows } from './client-lane-model.js'
import {
  ATTENTION_PATH,
  LANE_DECK_PANE_ID,
  LOOPS_PATH,
  ROLE_LOG_PATH,
  str
} from './client-shared.js'

export function createLaneNavigation({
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
  openLaneHumanSession,
  resolvePrimaryLaneSessionId
}) {
  const setLanesOpen = val => {
    const next = Boolean(val)
    $lanesOpen.set(next)
    ctx.storage?.set?.('lanesOpen', next)
  }

  const toggleLanesOpen = () => setLanesOpen(!$lanesOpen.get())

  const setLaneDeckSection = (id, open) => {
    if (!LANE_DECK_SECTION_IDS.includes(id)) return
    const next = { ...$laneDeckSections.get(), [id]: Boolean(open) }
    $laneDeckSections.set(next)
    ctx.storage?.set?.('laneDeckSections', next)
  }

  const toggleLaneDeckSection = id => setLaneDeckSection(id, !$laneDeckSections.get()?.[id])

  const openLoopsPortfolio = () => {
    $loopsMode.set('portfolio')
    $selectedDagKey.set(null)
    host.navigate?.(LOOPS_PATH)
    void fetchLoops()
  }

  const openLoopDetail = (lane, tab = 'progress', { campaign = null, dagKey = null, group = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) { openLoopsPortfolio(); return }
    $selectedLoopLane.set(laneKey)
    $selectedLoopCampaign.set(campaign || null)
    $selectedLoopTab.set(tab || 'progress')
    $selectedDagKey.set(dagKey || null)
    if (group != null) $explorerGroupFilter.set(group)
    $loopsMode.set('detail')
    host.navigate?.(LOOPS_PATH)
    void fetchLoopView(laneKey, { campaign })
  }

  const openLoopSetup = repoPath => {
    const rp = str(repoPath).trim()
    $setupRepoPath.set(rp)
    $setupPreview.set(null)
    $setupPreviewError.set('')
    $loopsMode.set('setup')
    host.navigate?.(LOOPS_PATH)
    if (rp) void previewLoopBootstrap(rp)
  }

  const syncFocusedSessionLane = sid => {
    const clean = str(sid).trim()
    if (!clean) return
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    if (!focusedSessionMatchesLoopsGateway()) {
      if ($laneDeckMode.get() !== 'portfolio') {
        $laneDeckAutoHidden.set(true)
        emitLaneDeckChanged()
      }
      return
    }
    const matchedLane = matchLaneForSessionId(clean)
    if (matchedLane) {
      if ($laneDeckAutoHidden.get()) $laneDeckAutoHidden.set(false)
      if ($selectedLoopLane.get() !== matchedLane) {
        $selectedLoopLane.set(matchedLane)
        void fetchLoopView(matchedLane, { silent: true })
      }
      emitLaneDeckChanged()
      return
    }
    const nonLane = $nonLaneSessionIds.get() || {}
    if (nonLane[plain] || nonLane[clean] || $laneSessionsHydrated.get()) {
      if ($laneDeckMode.get() !== 'portfolio') {
        $laneDeckAutoHidden.set(true)
        emitLaneDeckChanged()
      }
    }
    if (!nonLane[plain] && !nonLane[clean] && knownLaneSpecs().length > 0) {
      void resolveUnknownSessionLane(clean)
    }
  }

  const hydrateThreeColumnAfterLoops = async () => {
    await fetchLaneSessions({ silent: true })
    const focusedSid = str(host.state.focusedStoredSessionId?.get?.() || '').trim()
    let focusedLane = focusedSid ? matchLaneForSessionId(focusedSid) : ''
    if (focusedSid && !focusedLane) {
      const plain = focusedSid.includes(':') ? focusedSid.split(':').pop() : focusedSid
      const nonLane = $nonLaneSessionIds.get() || {}
      if (!nonLane[plain] && !nonLane[focusedSid]) {
        focusedLane = await resolveUnknownSessionLane(focusedSid)
      }
    }
    const curSel = str($selectedLoopLane.get() || '').trim()
    if (focusedLane) {
      $laneDeckAutoHidden.set(false)
      if (curSel !== focusedLane) $selectedLoopLane.set(focusedLane)
      if (!$loopViewByLane.get()?.[focusedLane]) void fetchLoopView(focusedLane, { silent: true })
      return
    }
    if (!curSel) {
      const rows = buildSidebarLaneRows({
        loopsData: $loopsData.get(),
        loopsGateway: $loopsGateway.get(),
        attention: $attention.get(),
        asksHealthy: $asksHealthy.get(),
        matchLoopForEntry
      })
      if (rows.length > 0) {
        $selectedLoopLane.set(rows[0].lane)
        void fetchLoopView(rows[0].lane, { silent: true })
      }
    }
  }

  const setLaneDeckOpen = val => {
    const next = Boolean(val)
    $laneDeckOpen.set(next)
    if (next) $laneDeckAutoHidden.set(false)
    ctx.storage?.set?.('laneDeckOpen', next)
    if (next) {
      host.undismissPane?.(LANE_DECK_PANE_ID)
      host.revealPane?.(LANE_DECK_PANE_ID)
    }
    emitLaneDeckChanged()
  }

  const toggleLaneDeck = () => setLaneDeckOpen(!$laneDeckOpen.get() || $laneDeckAutoHidden.get())

  /** Three-Column Lane Selection: focuses/opens human Lane Chat in Middle Column + opens Lane Deck in Right Column. */
  const selectSidebarLane = (lane, { openChat = true, tab = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) { openLaneDeckPortfolio(); return }
    $selectedLoopLane.set(laneKey)
    $loopsMode.set('detail')
    $laneDeckMode.set('detail')
    if (tab) setLaneDeckSection(tab, true)
    $laneDeckAutoHidden.set(false)
    setLaneDeckOpen(true)
    void fetchLoopView(laneKey)
    if (openChat) {
      const cachedSid = str($laneSessionsByLane.get()?.[laneKey]?.primarySessionId || '').trim()
      if (cachedSid) {
        void openLaneHumanSession(cachedSid)
      } else {
        // Immediately exit /loops, /attention, or /role-log back to chat, then open (or lazily create) repopt: <Repo> session
        const curPath = currentHashPath()
        if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
          host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
        }
        void resolvePrimaryLaneSessionId(laneKey, { autoCreate: true }).then(sid => {
          if (sid && $selectedLoopLane.get() === laneKey) void openLaneHumanSession(sid, { fallbackExitRoute: false })
        })
      }
    }
  }

  /** Opens All-Lanes Fleet Matrix in the Right Column without hijacking Middle Chat into #/loops. */
  const openLaneDeckPortfolio = () => {
    $loopsMode.set('portfolio')
    $laneDeckMode.set('portfolio')
    $laneDeckAutoHidden.set(false)
    setLaneDeckOpen(true)
    const curPath = currentHashPath()
    if (curPath === LOOPS_PATH || curPath === ROLE_LOG_PATH) {
      host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
    }
    void fetchLoops({ silent: true })
  }

  return {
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
  }
}
