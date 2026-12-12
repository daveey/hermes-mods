// One lifecycle owner for canonical projections. Typed slices retain their own
// authority: a global Inbox ask snapshot never vouches for a session model.
export const CANONICAL_STORE_EVENT = 'hermes:canonical-store-changed'
export function createCanonicalStore({ subscribe, event, document: doc = globalThis.document,
  setInterval: every = globalThis.setInterval, clearInterval: clear = globalThis.clearInterval } = {}) {
  const slices = new Map()
  // Flights include ingestion, not just HTTP: every consumer awaits the same
  // committed typed projection. Never merge global asks into scoped models.
  const flights = new Map()
  const read = (id, committed = false) => {
    if (disposed) return Promise.resolve(false)
    const slice = slices.get(id)
    if (!slice) return Promise.resolve(false)
    const prior = flights.get(slice)
    if (prior) return prior
    const p = Promise.resolve().then(() => {
      if (disposed || slices.get(id) !== slice) return false
      return (committed ? slice.reconcile || slice.refresh : slice.refresh)?.()
    }).finally(() => {
      if (flights.get(slice) === p) flights.delete(slice)
    })
    flights.set(slice, p)
    return p
  }
  // A completed write must not join a pre-write snapshot. Multiple invalidations
  // during one flight share exactly one subsequent read/reducer pass.
  const invalidations = new Map()
  const invalidate = id => {
    const slice = slices.get(id)
    if (disposed || !slice) return Promise.resolve(false)
    const queued = invalidations.get(slice)
    if (queued) { queued.dirty = true; return queued.promise }
    const entry = { dirty: true }
    entry.promise = (async () => {
      await Promise.resolve(flights.get(slice)).catch(() => {})
      let completed = false
      while (entry.dirty && !disposed && slices.get(id) === slice) {
        entry.dirty = false
        const result = await read(id, true)
        if (result === false) return false
        completed = true
      }
      return completed
    })().finally(() => { if (invalidations.get(slice) === entry) invalidations.delete(slice) })
    invalidations.set(slice, entry)
    return entry.promise
  }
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
    read,
    invalidate,
    // Identity, not a copied snapshot: all consumer doors see the same atoms/cache.
    get: id => slices.get(id)?.state || null,
    attach({ id, state, refresh, reconcile, changed, show, interval }) {
      if (disposed) throw Error('Canonical store retired')
      const prior = slices.get(id)
      if (prior) throw Error(`Canonical slice already attached: ${id}`)
      const slice = { id, state, refresh, reconcile, changed, show }
      slice.timer = every(() => { if (visible() && slices.get(id) === slice) call(() => read(id)) }, interval)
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
