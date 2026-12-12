// Per-view PluginContext derived from the ONE workspace context. Each view keeps the backend namespace
// (/api/plugins/<view>) and storage keys it had as a standalone plugin; the host sees a single plugin and
// every view shares one gateway-event tap.
import { host } from '@hermes/plugin-sdk'

const MISSING = Symbol('missing')

// One host subscription fans out to every view (exact type or '*'), instead of one tap per plugin.
export function createEventHub(ctx) {
  const listeners = new Map()
  let dispose = null
  const dispatch = event => {
    for (const type of new Set([event?.type, '*'])) {
      for (const fn of [...(listeners.get(type) || [])]) {
        try { fn(event) } catch (error) { console.error('[workspace] event listener failed', error) }
      }
    }
  }
  return {
    on(type, listener) {
      if (typeof ctx.onEvent !== 'function') return () => {}
      if (!dispose) dispose = ctx.onEvent('*', dispatch)
      const set = listeners.get(type) || new Set()
      set.add(listener)
      listeners.set(type, set)
      return () => {
        set.delete(listener)
        if (!set.size) listeners.delete(type)
        if (!listeners.size && dispose) { dispose(); dispose = null }
      }
    },
    size: () => [...listeners.values()].reduce((n, s) => n + s.size, 0)
  }
}

const suffixOf = path => {
  const s = String(path).startsWith('/') ? String(path) : `/${path}`
  if (s.split(/[?#]/, 1)[0].split('/').includes('..')) throw new Error(`workspace rest: illegal path traversal in "${path}"`)
  return s
}

const readAtom = fn => { try { return fn() } catch { return undefined } }

// Same routing as the host's ctx.rest, aimed at /api/plugins/<view> (that view's own backend) instead of /workspace.
export function viewRest(view, bridge = () => (typeof window !== 'undefined' ? window.hermesDesktop?.api : null)) {
  return async (path, opts = {}) => {
    const api = bridge()
    if (!api) throw new Error('Hermes desktop bridge unavailable')
    const req = { path: `/api/plugins/${view}${suffixOf(path)}`, method: opts.method, body: opts.body, upload: opts.upload, timeoutMs: opts.timeoutMs }
    if (opts.passive) req.passive = true
    if (opts.connectionId) req.connectionId = opts.connectionId
    else {
      const conn = readAtom(() => host?.state?.connectionId?.get?.())
      if (conn) req.connectionId = conn
    }
    if (opts.profile !== undefined) {
      if (opts.profile) req.profile = opts.profile
      if (opts.profile !== null) req.priority = 'foreground'
    } else if (!opts.connectionId) {
      const profile = readAtom(() => host?.state?.profile?.get?.())
      if (profile) req.profile = profile
    }
    if (opts.priority === 'foreground') req.priority = 'foreground'
    return api(req)
  }
}

// Reads the view's pre-merge key (hermes.plugin.<view>.<key>) when the new one is unset, so saved UI state survives.
export function viewStorage(view, storage, local = () => globalThis.localStorage) {
  const scoped = key => `${view}.${key}`
  return {
    get(key, fallback) {
      const hit = storage?.get?.(scoped(key), MISSING)
      if (hit !== MISSING && hit !== undefined) return hit
      try {
        const raw = local()?.getItem(`hermes.plugin.${view}.${key}`)
        if (raw !== null && raw !== undefined) return JSON.parse(raw)
      } catch {}
      return fallback
    },
    set: (key, value) => storage?.set?.(scoped(key), value),
    remove: key => storage?.remove?.(scoped(key))
  }
}

export function createViewContext(ctx, view, hub) {
  const v = Object.create(ctx)
  const scope = c => ({ ...c, id: `${view}-${c.id}` })
  v.view = view
  v.register = c => ctx.register(scope(c))
  v.registerMany = cs => ctx.registerMany(cs.map(scope))
  v.onEvent = (type, listener) => { const off = hub.on(type, listener); ctx.onDispose(off); return off }
  v.rest = viewRest(view)
  v.storage = viewStorage(view, ctx.storage)
  return v
}
