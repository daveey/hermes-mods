// The confined module loader cannot import another plugin's graph. Attach the
// existing Inbox slice by identity to the lifecycle-owned canonical service.
// With Panel disabled Inbox retains its standalone transport; handoff never
// creates a second reducer, atom set, or in-flight read owner.
import { POLL_MS, SESSION_PANEL_CHANGED_EVENT } from './client-shared.js'
export const CANONICAL_STORE_EVENT = 'hermes:canonical-store-changed'
// Cross-consumer reads include the existing typed reducer and optimistic fences.
// No session is guessed from a global ask; the model owner refreshes its own targets.
export function reconcileCanonicalInbox(refresh, { models = false, window: win = globalThis.window } = {}) {
  const service = win?.__sessionPanel?.projection
  if (typeof service?.invalidate !== 'function' || !service.get('inbox')) return refresh()
  return Promise.all([
    Promise.resolve(service.invalidate('inbox')).then(done => done === false ? refresh() : done),
    ...(models ? [service.invalidate('session-panel')] : [])
  ])
}
export function linkCanonicalStore(store, { subscribe, window: win = globalThis.window,
  document: doc = globalThis.document, setInterval: every = globalThis.setInterval,
  clearInterval: clear = globalThis.clearInterval } = {}) {
  let current = null, stop = null, disposed = false
  const slice = { id: 'inbox', state: store, refresh: store.refresh, reconcile: store.refreshCommitted || store.refresh,
    changed: store.onPanelChanged, show: store.onShow, interval: POLL_MS }
  const standalone = () => {
    const off = subscribe?.(SESSION_PANEL_CHANGED_EVENT, store.onPanelChanged)
    const timer = every(() => { if (!doc?.hidden) void store.refresh() }, POLL_MS)
    const show = () => { if (!doc?.hidden) void store.onShow() }
    doc?.addEventListener?.('visibilitychange', show)
    return () => {
      clear(timer)
      if (typeof off === 'function') off()
      doc?.removeEventListener?.('visibilitychange', show)
    }
  }
  const bind = () => {
    if (disposed) return
    const service = win?.__sessionPanel?.projection
    const next = service?.version === 1 ? service : null
    if (stop && current === next) return
    stop?.()
    current = next
    stop = next ? next.attach(slice) : standalone()
  }
  win?.addEventListener?.(CANONICAL_STORE_EVENT, bind)
  bind()
  return () => {
    if (disposed) return
    disposed = true
    win?.removeEventListener?.(CANONICAL_STORE_EVENT, bind)
    stop?.()
  }
}
