import { host } from '@hermes/plugin-sdk'
import { beginLaneTiming, cancelLaneTiming } from './client-panel-rum.js'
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
  cachedCanonicalLaneSessionId,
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
    void fetchLoopView(laneKey, { campaign, compact: false })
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
        void fetchLoopView(matchedLane, { silent: true, compact: true, coalesce: true })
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
    // Canonical bindings arrive with /loops; session metadata must not gate
    // the right pane over high-latency gateway connections.
    const sessions = fetchLaneSessions({ silent: true })
    const focusedSid = str(host.state.focusedStoredSessionId?.get?.() || '').trim()
    const plainSid = focusedSid.includes(':') ? focusedSid.split(':').pop() : focusedSid
    let focusedLane = focusedSessionMatchesLoopsGateway()
      ? knownLaneSpecs().find(sp => sp.sessionId && (sp.sessionId === focusedSid || sp.sessionId === plainSid))?.lane || matchLaneForSessionId(focusedSid)
      : ''
    if (focusedSid && !focusedLane) {
      await sessions
      if (focusedSid !== str(host.state.focusedStoredSessionId?.get?.() || '').trim()) return
      if (!focusedSessionMatchesLoopsGateway()) return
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
      if (!$loopViewByLane.get()?.[focusedLane]) void fetchLoopView(focusedLane, { silent: true, compact: true, coalesce: true })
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
        if (!$loopViewByLane.get()?.[rows[0].lane]) void fetchLoopView(rows[0].lane, { silent: true, compact: true, coalesce: true })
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

  let laneSelectSeq = 0

  /** Three-Column Lane Selection: focuses/opens human Lane Chat in Middle Column + opens Lane Deck in Right Column. */
  const selectSidebarLane = (lane, { openChat = true, tab = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) { openLaneDeckPortfolio(); return }
    const selectSeq = ++laneSelectSeq
    beginLaneTiming($selectedLoopLane, laneKey, str($loopsGateway.get() || ''), true)
    $selectedLoopLane.set(laneKey)
    $loopsMode.set('detail')
    $laneDeckMode.set('detail')
    if (tab) setLaneDeckSection(tab, true)
    $laneDeckAutoHidden.set(false)
    setLaneDeckOpen(true)
    void fetchLoopView(laneKey, { compact: true, coalesce: true })
    if (openChat) {
      const isCurrentSelection = () => selectSeq === laneSelectSeq && $selectedLoopLane.get() === laneKey
      const reportOpenFailure = e => {
        if (isCurrentSelection()) host.notifyError?.(e, 'Could not open lane chat')
      }
      const openChatSession = async sid => {
        if (!await openLaneHumanSession(sid, { fallbackExitRoute: false })) {
          throw new Error('Could not open lane chat')
        }
      }
      const cachedSid = cachedCanonicalLaneSessionId?.(laneKey) || ''
      if (cachedSid) {
        // Switch the session pane immediately using the known canonical binding,
        // then revalidate against CP in the background so explicit rebinds or
        // null-clears still take effect without blocking click latency.
        void openChatSession(cachedSid).catch(reportOpenFailure)
      } else {
        const curPath = currentHashPath()
        if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
          host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
        }
      }
      void resolvePrimaryLaneSessionId(laneKey, { preserveCachedWhilePending: Boolean(cachedSid) }).then(sid => {
        if (!sid) throw new Error('The lane has no canonical chat session')
        if (isCurrentSelection() && sid !== cachedSid) {
          return openChatSession(sid)
        }
      }).catch(reportOpenFailure)
    }
  }

  /** Opens All-Lanes Fleet Matrix in the Right Column without hijacking Middle Chat into #/loops. */
  const openLaneDeckPortfolio = () => {
    cancelLaneTiming($selectedLoopLane)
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
