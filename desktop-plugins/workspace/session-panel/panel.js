// Split from session-panel/view.js: panel
import { FEED_FOCUS, FEED_PATH, cachedModel, connKey, feedFocus, feedVouches, feeds, healthCache, modelSubs, noteRecent, panelRoute, routeKey, unsupportedFeed } from './aurora-projection.js'
import { useEffect, useState } from 'react'
import * as sdk from '@hermes/plugin-sdk'
import { host, useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { PendingModel, checkModelDecision, chooseModelOption, decisionPresentation, modelDecisionStatus, openSessionAction, openUrl, openWorkingSessionAction, reconcileInboxAfterWrite, replyToAuroraAsk, retryAuroraDecision } from './decisions.js'
import { ACCENT_TEXT, ProcessView, attentionKeys, bodyFrame, buildBatchResolvePrompt, buildResolvePrompt, connectionForHubGateway, feedReconcile, ghostBtn, isCollapsed, modelApi, openTaskChip, panelErrorMessage, processRoute, readCollapsed, sendResolveToSession, str, submitSessionIdea, writeCollapsed } from './base.js'
import { renderModel } from './render.js'
// Keep this helper local: Desktop's module loader only accepts ./ imports.
function startPanelTiming(action) {
  const now = () => globalThis.performance?.now?.() ?? Date.now()
  const start = now()
  let done = false
  return () => {
    if (done) return
    done = true
    try { host.rum?.action?.(action, Math.max(0, now() - start) / 1000) } catch {}
  }
}

// Each mounted panel owns a short lease; sidebar registrations are not visibility.
// Scopes whose mounted Panel hosts the decision queue in its body.
const hostedScopes = new Map()
const hostingChanged = () => { try { window.dispatchEvent?.(new window.Event('hermes:session-panel-hosting')) } catch {} }
/** A mounted panel replaces legacy progress even while its model is loading or unavailable.
 * Never use this presentation predicate as decision or data authority. */
export function ownsProgress(route) {
  const own = panelRoute()
  return !!route?.connectionId && route.connectionId === own.connectionId && !!route.session && route.session === own.session &&
    (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** Whether a mounted Panel hosts the queue for the focused chat. The connection comes from this plugin's own
 * route (one source); the caller's session and profile must still be the focused ones. */
export function hostsQueue(route) {
  const own = panelRoute()
  return !!route?.session && route.session === own.session && (route.profile || 'default') === own.profile && (hostedScopes.get(routeKey(own)) || 0) > 0
}
/** Decision companion retired; session-panel renders Aurora asks directly. */
export function companionFor() {
  return null
}
export function watchPanel(route) {
  const subscriber = `panel-${Math.random().toString(36).slice(2)}-${Date.now()}`
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  if (!bridge || !route?.session || !route.connectionId) return () => {}
  const send = visible => {
    void Promise.resolve().then(() => bridge({ path: FEED_PATH, method: 'POST',
      connectionId: route.connectionId, profile: route.profile || 'default', timeoutMs: 5000,
      body: { sessions: [], subscriber, visible_session: visible ? route.session : null }
    })).catch(() => {})
  }
  const renew = () => send(typeof document === 'undefined' || !document.hidden)
  renew()
  const timer = setInterval(renew, 30000)
  if (typeof document !== 'undefined') document.addEventListener?.('visibilitychange', renew)
  return () => {
    clearInterval(timer)
    if (typeof document !== 'undefined') document.removeEventListener?.('visibilitychange', renew)
    send(false)
  }
}
export function Panel() {
  const [, tick] = useState(0)
  const [retry, setRetry] = useState(0)
  const [pending, setPending] = useState(null)
  const [process, setProcess] = useState(null)
  const [expandedKeys, setExpandedKeys] = useState(() => new Set())
  const [resolvingKeys, setResolvingKeys] = useState(() => new Set())
  const [filterMode, setFilterMode] = useState('all')
  const [ideaPrompt, setIdeaPrompt] = useState(null) // { lane, value, submitting } | null
  useValue(host.state.focusedStoredSessionId)
  useValue(host.state.focusedSessionOwner || host.state.connectionId)
  useValue(host.state.connectionId)
  useValue(host.state.profile || host.state.connectionId)
  const route = panelRoute(), scope = routeKey(route)
  useEffect(() => { setProcess(null); setExpandedKeys(new Set()); setResolvingKeys(new Set()); setFilterMode('all') }, [scope])
  useEffect(() => watchPanel(route), [scope])
  useEffect(() => {
    if (!route.session) return
    hostedScopes.set(scope, (hostedScopes.get(scope) || 0) + 1); hostingChanged()
    return () => { const n = (hostedScopes.get(scope) || 1) - 1; if (n > 0) hostedScopes.set(scope, n); else hostedScopes.delete(scope); hostingChanged() }
  }, [scope])
  useEffect(() => {
    const fn = () => tick(v => v + 1)
    modelSubs.add(fn)
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('hermes-lane-deck-change', fn)
    }
    return () => {
      modelSubs.delete(fn)
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('hermes-lane-deck-change', fn)
      }
    }
  }, [])
  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) tick(v => v + 1) }, 1000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    let active = true
    noteRecent(route)
    setPending({ scope, waiting: true })
    void feedReconcile(route)
    const wait = ms => new Promise(r => setTimeout(r, ms))
    void (async () => {
      await feedFocus(route, { active: () => active, wait })
      if (!active) return
      setPending({ scope, waiting: false })
      for (let i = 0; active && !cachedModel(route); i++) {
        await wait(FEED_FOCUS.retryMs[Math.min(i, FEED_FOCUS.retryMs.length - 1)])
        if (!active || cachedModel(route)) break
        await feedFocus(route, { active: () => active, wait, delays: [0] })
      }
    })()
    return () => { active = false }
  }, [scope, retry])
  const [loadTiming] = useState({ scope: null, finish: null })
  const model = decisionPresentation(cachedModel(route), route)
  const covered = Boolean(typeof window !== 'undefined' && window.__hermesLaneDeckCoversSession?.(route.session, route.connectionId))
  useEffect(() => {
    loadTiming.scope = scope
    loadTiming.finish = !covered && route.session && route.connectionId ? startPanelTiming('session_panel_load') : null
    return () => { loadTiming.finish = null }
  }, [scope, covered])
  useEffect(() => {
    if (model && !covered && loadTiming.scope === scope) {
      loadTiming.finish?.()
      loadTiming.finish = null
    }
  })
  if (!route.session) return null
  if (typeof window !== 'undefined' && typeof window.__hermesLaneDeckCoversSession === 'function' && window.__hermesLaneDeckCoversSession(route.session, route.connectionId)) {
    return null
  }
  if (unsupportedFeed(route)) return bodyFrame(jsx('div', { role: 'alert', 'data-session-panel-error': '',
    children: `Session panel isn't served for profile ${route.profile || 'default'} on ${route.connectionId}: ${feeds.get(connKey(route.connectionId, route.profile)).reason}. Retry when this gateway/profile serves the session panel.` }, 'error'))
  if (!model) return bodyFrame(jsx(PendingModel, { waiting: pending?.scope !== scope || pending.waiting, onRetry: () => setRetry(v => v + 1) }, 'pending'))
  const collapsed = isCollapsed(model, readCollapsed(scope))
  const markResolving = keys => {
    setResolvingKeys(prev => { const next = new Set(prev); for (const k of keys) next.add(k); return next })
    setTimeout(() => {
      setResolvingKeys(prev => {
        if (!keys.some(k => prev.has(k))) return prev
        const next = new Set(prev); for (const k of keys) next.delete(k); return next
      })
    }, 90_000)
  }
  const panelHealth = healthCache.get(scope) || null
  const panel = renderModel(model, {
    operatorRoute: route,
    companion: null,
    panelHealth,
    // Cold/legacy cache has no source clock: absence of a heartbeat is not a voucher.
    vouched: feedVouches(route),
    collapsed,
    currentSession: route.session,
    expandedKeys,
    resolvingKeys,
    filterMode,
    onFilterChange: setFilterMode,
    onToggleExpand: key => setExpandedKeys(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key); else next.add(key)
      return next
    }),
    onResolve: (row, { section = 'waiting', note = '' } = {}) => {
      const enriched = panelHealth?.rows?.[row.key] ? { ...row, health: row.health || panelHealth.rows[row.key] } : row
      const prompt = buildResolvePrompt(enriched, { note, section })
      void sendResolveToSession(route.session, prompt).then(outcome => {
        if (outcome === 'submitted') markResolving([row.key])
      })
    },
    onResolveBatch: entries => {
      if (!entries?.length) return
      const enriched = entries.map(e => ({ ...e, row: panelHealth?.rows?.[e.row.key] ? { ...e.row, health: e.row.health || panelHealth.rows[e.row.key] } : e.row }))
      const prompt = buildBatchResolvePrompt(enriched)
      void sendResolveToSession(route.session, prompt).then(outcome => {
        if (outcome === 'submitted') markResolving(entries.map(e => e.row.key))
      })
    },
    onOpenLoop: lane => {
      if (typeof window !== 'undefined' && window.__inbox?.store?.selectSidebarLane) {
        window.__inbox.store.selectSidebarLane(lane)
      } else if (typeof window !== 'undefined' && window.__inbox?.store?.openLoopDetail) {
        window.__inbox.store.openLoopDetail(lane, 'progress')
      } else {
        host.navigate?.('/loops')
      }
    },
    onAddIdea: lane => {
      setIdeaPrompt(prev => (prev ? null : { lane: str(lane), value: '', submitting: false }))
    },
    onToggle: () => { writeCollapsed(scope, collapsed ? null : attentionKeys(model)); tick(v => v + 1) },
    onChoose: (row, option) => void chooseModelOption(row, option, route),
    onReply: (row, text) => void replyToAuroraAsk(row, text, route),
    onRetry: row => void retryAuroraDecision(row),
    decisionStatus: modelDecisionStatus, onCheck: row => void checkModelDecision(row),
    onAction: (row, action) => {
      if (action.kind === 'open_url') { void openUrl(action.url); return }
      if (action.kind === 'open_session') { void openSessionAction(action, route); return }
      if (action.kind === 'open_working_session') { void openWorkingSessionAction(action, route); return }
      if (action.kind === 'open_process') {
        try {
          if (typeof host.requestProfile !== 'function' || !sdk.Dialog) throw Error('Opening processes requires a newer Desktop build.')
          const target = Object.freeze({...action.target, title: row.title, detail: row.detail})
          const ownerRoute = processRoute(target)
          setProcess({target, route: ownerRoute, scope})
        } catch (e) { host.notify?.({kind: 'error', message: String(e?.message || e)}) }
        return
      }
      const t = action.target
      if (!t?.id) return
      const isAuroraGateway = str(t.gateway).toLowerCase() === 'aurora'
      const connectionId = t.gateway && !isAuroraGateway
        ? (connectionForHubGateway(t.gateway) || null)
        : route.connectionId
      if (!connectionId) { host.notify?.({ kind: 'error', message: 'Card owner connection unavailable.' }); return }
      if (action.kind === 'operator_release' || action.kind === 'operator_archive' || action.kind === 'operator_undefer' || action.kind === 'operator_dismiss_outcome') {
        const profile = t.profile || route.profile || 'default'
        const isDismiss = action.kind === 'operator_dismiss_outcome'
        const isUndefer = action.kind === 'operator_undefer'
        const isRelease = action.kind === 'operator_release' || isUndefer
        const actionName = isDismiss ? 'dismiss_outcome' : (isUndefer ? 'undefer' : (isRelease ? 'release' : 'archive'))
        const stripRemotePrefix = e => String(e?.message || e).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
        // Unified Aurora /session-panel/card-action; undefer falls back to release on older hubs (400).
        const runAction = modelApi('/api/plugins/session-panel/card-action', {
          connectionId, profile,
          method: 'POST',
          body: { cardId: t.id, action: actionName, session: route.session }
        }).catch(e => {
          const msg = stripRemotePrefix(e)
          if (isUndefer && /^400\b/.test(msg)) {
            return modelApi('/api/plugins/session-panel/card-action', {
              connectionId, profile,
              method: 'POST',
              body: { cardId: t.id, action: 'release', session: route.session }
            })
          }
          throw e
        })
        const verb = isDismiss ? 'Dismissed' : (isUndefer ? 'Undeferred' : isRelease ? 'Released' : 'Archived')
        void runAction.then(() => {
          host.notify?.({ kind: 'success', message: `${verb} ${t.id}` })
          void feedReconcile(route)
          reconcileInboxAfterWrite()
        }).catch(e => {
          host.notify?.({ kind: 'error', message: panelErrorMessage(e) })
        })
        return
      }
      void openTaskChip({ id: t.id, kind: 'kanban', gatewayId: t.gateway, profile: t.profile, board: t.board, connectionId })
    }
  })
  return jsxs('div', {children: [
    panel,
    ideaPrompt && jsxs('div', {
      'data-session-idea-bar': '',
      style: { display: 'flex', alignItems: 'center', gap: 6, padding: '6px 12px', borderBottom: '1px solid var(--border)', fontSize: 12 },
      children: [
        jsx('input', {
          type: 'text',
          'data-session-idea-input': '',
          value: ideaPrompt.value,
          placeholder: ideaPrompt.lane ? `Idea for ${ideaPrompt.lane}…` : 'Record loop idea…',
          onChange: e => setIdeaPrompt(p => (p ? { ...p, value: e.target.value } : p)),
          onKeyDown: e => {
            if (e.key === 'Escape') { setIdeaPrompt(null); return }
            if (e.key === 'Enter' && ideaPrompt.value.trim() && !ideaPrompt.submitting) {
              setIdeaPrompt(p => (p ? { ...p, submitting: true } : p))
              void submitSessionIdea({ lane: ideaPrompt.lane, title: ideaPrompt.value }, route).then(ok => {
                setIdeaPrompt(ok ? null : p => (p ? { ...p, submitting: false } : p))
              })
            }
          },
          style: { flex: 1, height: 24, padding: '0 8px', borderRadius: 5, border: '1px solid var(--border)', background: 'transparent', color: 'var(--foreground)', fontSize: 12 }
        }),
        jsx('button', {
          type: 'button',
          disabled: ideaPrompt.submitting || !ideaPrompt.value.trim(),
          onClick: () => {
            setIdeaPrompt(p => (p ? { ...p, submitting: true } : p))
            void submitSessionIdea({ lane: ideaPrompt.lane, title: ideaPrompt.value }, route).then(ok => {
              setIdeaPrompt(ok ? null : p => (p ? { ...p, submitting: false } : p))
            })
          },
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', cursor: 'pointer', color: ACCENT_TEXT },
          children: ideaPrompt.submitting ? 'Saving…' : 'Save'
        }),
        jsx('button', {
          type: 'button',
          onClick: () => setIdeaPrompt(null),
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 6px', cursor: 'pointer' },
          children: '×'
        })
      ]
    }),
    process?.scope === scope && jsx(ProcessView, {
      target: process.target, route: process.route, onClose: () => setProcess(null)
    })
  ]})
}
