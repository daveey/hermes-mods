export const calls = []
const sig = v => {
  const subs = new Set()
  return {
    v,
    get() {
      return this.v
    },
    set(x) {
      this.v = x
      subs.forEach(f => f(x))
    },
    subscribe(f) {
      subs.add(f)
      return () => subs.delete(f)
    }
  }
}
export const state = {
  focusedStoredSessionId: sig('S1'),
  focusedSessionId: sig('R1'),
  focusedSessionProfile: sig('default'),
  busyBySession: sig({ R1: false, R2: false })
}
export const host = {
  state,
  notify: m => calls.push(['notify', m.kind, m.message]),
  openSession: id => calls.push(['openSession', id]),
  request: async (m, p) => {
    calls.push(['request', m, p])
    if (m === 'session.create') return { session_id: 'R_CONT', stored_session_id: 'S_CONT' }
    if (m === 'prompt.submit') return { status: 'streaming' }
    if (m === 'session.archive') return { archived: Boolean(p.archived), session_key: p.session_id }
    return {}
  }
}
export const useValue = s => s.get()
export const COMPOSER_AREAS = { top: 'top' }
export const PALETTE_AREA = 'palette'
export const KEYBINDS_AREA = 'keybinds'
