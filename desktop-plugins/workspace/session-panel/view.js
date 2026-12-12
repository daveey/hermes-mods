/** Session Panel: render the hub's PanelModel v1; no local work-state inference. */
import { COMPOSER_AREAS, host } from '@hermes/plugin-sdk'
import { CANONICAL_STORE_EVENT, createCanonicalStore } from './canonical-store.js'
import { FEED_CATCHUP_MS, FEED_EVENT, cachedModel, covers, feedIsLive, feedPass, feedPassCommitted, feedVouches, feeds, healthCache, modelSubs, onFeedEvent, requestRefresh, watchSidebar } from './aurora-projection.js'
import { jsx } from 'react/jsx-runtime'
import { ID, VERSION, clockRow, setOsApi } from './base.js'
import { Panel, hostsQueue, ownsProgress } from './panel.js'
import { showsDecision } from './decisions.js'
export { CountSquare, DEFERRED_THRESHOLD_S, DELIVERY_COLOR, DEPLOY_COLOR, DirectiveComposer, LaneControl, PANEL_MAX_HEIGHT, ProcessView, SECTION_COLOR, askRows, attentionKeys, bodyFrame, buildBatchResolvePrompt, buildResolvePrompt, clockRow, connectionForHubGateway, deliveryWait, detectSessionLane, directiveRoute, expireDiagnostics, expireNativeWaits, feedReconcile, formatClockText, formatShortWait, formatWaitDuration, formatWaitSummary, getOsApi, isCollapsed, isDeferredWait, isDirectlyDeferred, keepTextSelectable, modelAsks, modelFreshness, openTaskChip, panelErrorMessage, pipCategory, plain, processRoute, readCollapsed, readLaneControl, readProcessView, renderWaitEta, resetFeedForTests, rowAnomaly, rowMenuItems, sectionPips, sendCardDirective, setOsApi, submitSessionIdea, updateLaneControl, waitCategory, waitColor, waitReadout, writeCollapsed } from './base.js'
export {
  WARM_RECENT,
  WARM_SIDEBAR,
  WARM_MAX,
  MODEL_CACHE_MAX,
  readRecent,
  noteRecent,
  warmTargets,
  FEED_EVENT,
  FEED_CATCHUP_MS,
  FEED_STALE_MS,
  FEED_STARTING,
  covers,
  feedIsLive,
  feedVouches,
  REFRESH_COOLDOWN_MS,
  ingestBundle,
  feedTargets,
  feedCatchUp,
  onFeedEvent,
  PEEK_SLICE,
  feedPeek,
  feedPass,
  feedPassCommitted,
  SIDEBAR_SETTLE_MS,
  watchSidebar,
  requestRefresh,
  FEED_FOCUS,
  feedFocus,
  cachedModel,
  validModel
} from './aurora-projection.js'
export { renderModel } from './render.js'
export { PendingModel, checkModelDecision, chooseModelOption, decisionPresentation, modelDecisionStatus, openSessionAction, openUrl, openWorkingSessionAction, replyToAuroraAsk, retryAuroraDecision, showsDecision } from './decisions.js'
export { Panel, companionFor, hostsQueue, ownsProgress, watchPanel } from './panel.js'

export default {
  id: ID,
  name: 'Session Panel',
  register(ctx) {
    setOsApi(ctx?.os || null)
    ctx.register({ id: 'panel', area: COMPOSER_AREAS.top, order: -30, render: () => jsx(Panel, {}) })
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const projection = createCanonicalStore({ subscribe, event: FEED_EVENT })
    projection.attach({ id: 'session-panel', state: { cachedModel, healthCache, feeds, modelSubs, requestRefresh },
      refresh: feedPass, reconcile: feedPassCommitted, changed: onFeedEvent, interval: FEED_CATCHUP_MS })
    const facade = { active: true, version: VERSION, projection, covers, ownsProgress, feedVouches, feedIsLive, cachedModel, showsDecision, clockRow, hostsQueue, requestRefresh }
    const announce = () => { if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') window.dispatchEvent(new window.Event(CANONICAL_STORE_EVENT)) }
    if (typeof window !== 'undefined') window.__sessionPanel = facade
    announce()
    const offSidebar = watchSidebar()
    const feedFirst = setTimeout(() => void projection.read('session-panel'), 1_000)
    return () => {
      clearTimeout(feedFirst)
      if (typeof window !== 'undefined' && window.__sessionPanel === facade) {
        delete window.__sessionPanel
        announce()
      }
      projection.dispose()
      offSidebar()
    }
  }
}
