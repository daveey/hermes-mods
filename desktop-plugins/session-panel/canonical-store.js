// One lifecycle owner for canonical projections. Typed slices retain their own
// authority: a global Inbox ask snapshot never vouches for a session model.
export const CANONICAL_STORE_EVENT = 'hermes:canonical-store-changed'
export function createCanonicalStore({ subscribe, event, document: doc = globalThis.document,
  setInterval: every = globalThis.setInterval, clearInterval: clear = globalThis.clearInterval } = {}) {
  const slices = new Map()
  let disposed = false
  const visible = () => !doc?.hidden
  const call = fn => { try { Promise.resolve(fn?.()).catch(() => {}) } catch {} }
  const off = subscribe?.(event, ev => {
    for (const slice of slices.values()) call(() => slice.changed?.(ev))
  })
  const onShow = () => {
    if (visible()) for (const slice of slices.values()) call(slice.show || slice.refresh)
  }
  doc?.addEventListener?.('visibilitychange', onShow)
  const detach = slice => {
    if (slices.get(slice.id) !== slice) return
    slices.delete(slice.id)
    clear(slice.timer)
  }
  return {
    version: 1,
    // Identity, not a copied snapshot: all consumer doors see the same atoms/cache.
    get: id => slices.get(id)?.state || null,
    attach({ id, state, refresh, changed, show, interval }) {
      if (disposed) throw Error('Canonical store retired')
      const prior = slices.get(id)
      if (prior) throw Error(`Canonical slice already attached: ${id}`)
      const slice = { id, state, refresh, changed, show }
      slice.timer = every(() => { if (visible() && slices.get(id) === slice) call(refresh) }, interval)
      slices.set(id, slice)
      return () => detach(slice)
    },
    dispose() {
      if (disposed) return
      disposed = true
      for (const slice of [...slices.values()]) detach(slice)
      if (typeof off === 'function') off()
      doc?.removeEventListener?.('visibilitychange', onShow)
    }
  }
}
