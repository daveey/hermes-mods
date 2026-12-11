import { host } from '@hermes/plugin-sdk'
import { OVERLAY_PATH_RE, currentHashPath } from './client-desktop-layout.js'
import { routeFor, routedGateway } from './client-feeds.js'
import {
  ATTENTION_PATH,
  LOCAL,
  LOOPS_PATH,
  ROLE_LOG_PATH,
  log,
  str
} from './client-shared.js'

export function createNavigation({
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
}) {
  const recordNonAttentionRoute = path => {
    if (!path || path === ATTENTION_PATH || path === LOOPS_PATH || path === ROLE_LOG_PATH || OVERLAY_PATH_RE.test(path)) return
    $lastSessionRoute.set(path)
  }

  const setOnLoopsRoute = v => {
    const next = Boolean(v)
    if ($onLoopsRoute.get() !== next) $onLoopsRoute.set(next)
    if (next) {
      if ($currentRoutePath.get() !== LOOPS_PATH) $currentRoutePath.set(LOOPS_PATH)
    } else if (currentHashPath() !== LOOPS_PATH) {
      syncRouteState()
    }
  }

  const syncRouteState = () => {
    const rawPath = currentHashPath()
    const path = rawPath || '/'
    if ($currentRoutePath.get() !== path) $currentRoutePath.set(path)
    if (path === ATTENTION_PATH) {
      if (!$onAttentionRoute.get()) $onAttentionRoute.set(true)
      if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
      if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
      return
    }
    if (path === LOOPS_PATH) {
      if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
      if (!$onLoopsRoute.get()) $onLoopsRoute.set(true)
      if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
      return
    }
    if (path === ROLE_LOG_PATH) {
      if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
      if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
      if (!$onRoleLogRoute.get()) $onRoleLogRoute.set(true)
      return
    }
    if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
    if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
    if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
    if (rawPath && rawPath !== '/' && !OVERLAY_PATH_RE.test(rawPath)) {
      recordNonAttentionRoute(rawPath)
    }
  }

  const openInboxTab = () => {
    if (($attention.get() || []).length > 0) setDrawerCollapsed(false)
    if (currentHashPath() === ATTENTION_PATH) {
      setOnAttentionRoute(true)
      setOnLoopsRoute(false)
      return
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const open = item => {
    const route = routeFor(item, routedGateway(), host.state.gateways?.get?.() ?? [])
    markRead(item)
    void host.openSession(item.session_id, route ? { route } : {}).catch(e => host.notifyError?.(e, 'Could not open inbox message'))
  }

  // Seam #2 Fix: materialize card working session + local worktree via session-panel before opening chat
  const openCardWorkingSession = async ({ cardId, sessionId = '', workerSessionId = '', wipBranch = '', gateway = '', profile = 'default' } = {}) => {
    const cid = str(cardId).trim()
    const gw = str(gateway || $loopsGateway.get() || routedGateway()).trim() || LOCAL
    const prof = str(profile || 'default').trim() || 'default'
    let targetSid = str(workerSessionId || sessionId).trim() || (cid ? `card_sess_${cid}` : '')
    if (cid) {
      const body = {
        session: str(sessionId).trim() || undefined,
        card_id: cid,
        cardId: cid,
        worker_session_id: str(workerSessionId).trim() || undefined,
        wip_branch: str(wipBranch).trim() || undefined
      }
      const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
      try {
        let res = null
        if (typeof api === 'function') {
          res = await api({
            path: '/api/plugins/session-panel/open-working-session',
            connectionId: gw,
            profile: prof,
            method: 'POST',
            timeoutMs: 40_000,
            body
          })
        } else if (typeof ctx.api === 'function') {
          res = await ctx.api({
            path: '/api/plugins/session-panel/open-working-session',
            connectionId: gw,
            profile: prof,
            method: 'POST',
            timeoutMs: 40_000,
            body
          })
        }
        if (str(res?.worker_session_id || res?.session_id).trim()) {
          targetSid = str(res.worker_session_id || res.session_id).trim()
        }
      } catch (e) {
        log('open-working-session materialize fallback', cid, str(e?.message || e))
      }
    }
    if (!targetSid) return false
    const route = routeFor({ gateway: gw, profile: prof }, routedGateway(), host.state.gateways?.get?.() ?? [])
    try {
      await host.openSession?.(targetSid, route ? { route } : {})
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not open working session')
      return false
    }
  }

  const openWorkingSession = async entry => {
    if (!entry) return false
    if (entry.kind === 'inbox' && entry.raw) markRead(entry.raw)
    if (str(entry.card_id).trim()) {
      return openCardWorkingSession({
        cardId: entry.card_id,
        sessionId: entry.session_id,
        workerSessionId: entry.workerSessionId || entry.raw?.worker_session_id || '',
        wipBranch: entry.wipBranch || entry.raw?.wip_branch || entry.raw?.context?.wip_branch || '',
        gateway: entry.gateway,
        profile: entry.profile
      })
    }
    const targetSid = str(entry.workerSessionId || entry.session_id).trim()
    if (!targetSid) return false
    const route = routeFor({ gateway: entry.gateway, profile: entry.profile }, routedGateway(), host.state.gateways?.get?.() ?? [])
    try {
      await host.openSession?.(targetSid, route ? { route } : {})
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not open working session')
      return false
    }
  }

  const setOnAttentionRoute = active => {
    const next = Boolean(active)
    if ($onAttentionRoute.get() !== next) $onAttentionRoute.set(next)
    if (next) {
      if ($currentRoutePath.get() !== ATTENTION_PATH) $currentRoutePath.set(ATTENTION_PATH)
    } else if (currentHashPath() !== ATTENTION_PATH) {
      syncRouteState()
    }
  }

  return {
    open,
    openCardWorkingSession,
    openInboxTab,
    openWorkingSession,
    setOnAttentionRoute,
    setOnLoopsRoute,
    syncRouteState
  }
}
