import { test } from 'node:test'
import assert from 'node:assert/strict'
import '../test-support/attention-inbox.mjs'
const { createCanonicalStore } = await import('../../session-panel/canonical-store.js')
const { linkCanonicalStore, CANONICAL_STORE_EVENT } = await import('../client-canonical-store.js')
function fixture() {
  const win = new EventTarget(), doc = new EventTarget()
  doc.hidden = false
  const timers = new Map(), handlers = new Set()
  const calls = { inbox: 0, panel: 0, show: 0, refresh: 0 }
  let serial = 0
  const env = { window: win, document: doc,
    setInterval(fn, ms) { const id = ++serial; timers.set(id, { fn, ms }); return id },
    clearInterval(id) { timers.delete(id) },
    subscribe(event, fn) { const h = { event, fn }; handlers.add(h); return () => handlers.delete(h) } }
  const inbox = { $asks: { get: () => ['ask'] }, refresh: () => calls.refresh++,
    onShow: () => calls.show++, onPanelChanged: ev => { if (!ev.payload?.heartbeat) calls.inbox++ } }
  const makeService = () => {
    const s = createCanonicalStore({ ...env, event: 'plugin.session-panel.changed' })
    s.attach({ id: 'session-panel', state: { owner: 'qualified' }, refresh: () => calls.panel++,
      changed: () => calls.panel++, interval: 60000 })
    return s
  }
  const publish = service => {
    win.__sessionPanel = service ? { projection: service } : undefined
    win.dispatchEvent(new Event(CANONICAL_STORE_EVENT))
  }
  const emit = payload => { for (const { fn } of [...handlers]) fn({ payload }) }
  return { env, win, doc, timers, handlers, calls, inbox, makeService, publish, emit }
}
for (const first of ['inbox', 'panel']) test(`one shared canonical owner in ${first}-first registration order`, () => {
  const f = fixture()
  let service, detach
  if (first === 'inbox') { detach = linkCanonicalStore(f.inbox, f.env); service = f.makeService(); f.publish(service) }
  else { service = f.makeService(); f.publish(service); detach = linkCanonicalStore(f.inbox, f.env) }
  assert.equal(service.get('inbox'), f.inbox)
  assert.equal(service.get('inbox').$asks, f.inbox.$asks, 'not a copied projection')
  assert.equal(service.get('session-panel').owner, 'qualified')
  assert.equal(f.handlers.size, 1, 'one push subscription for both slices')
  assert.equal(f.timers.size, 2, 'one bounded safety cadence per distinct feed shape')
  f.emit({ heartbeat: true }); assert.equal(f.calls.inbox, 0); assert.equal(f.calls.panel, 1)
  f.emit({ rev: 2 }); assert.equal(f.calls.inbox, 1); assert.equal(f.calls.panel, 2)
  f.doc.hidden = true
  for (const { fn } of f.timers.values()) fn()
  assert.equal(f.calls.refresh, 0); assert.equal(f.calls.panel, 2)
  f.doc.hidden = false; f.doc.dispatchEvent(new Event('visibilitychange'))
  assert.equal(f.calls.show, 1); assert.equal(f.calls.panel, 3)
  detach(); detach(); service.dispose(); service.dispose()
  assert.equal(f.handlers.size, 0); assert.equal(f.timers.size, 0)
})
test('provider disable/reload transfers the exact slice without double event delivery or refetch', () => {
  const f = fixture(), detach = linkCanonicalStore(f.inbox, f.env)
  const old = f.makeService(); f.publish(old)
  f.publish(null); old.dispose()
  assert.equal(f.handlers.size, 1); assert.equal(f.timers.size, 1)
  f.emit({ rev: 2 }); assert.equal(f.calls.inbox, 1)
  const next = f.makeService(); f.publish(next); f.publish(next)
  assert.equal(next.get('inbox'), f.inbox)
  assert.equal(f.handlers.size, 1); assert.equal(f.timers.size, 2)
  old.dispose()
  f.emit({ rev: 3 }); assert.equal(f.calls.inbox, 2)
  assert.equal(f.calls.refresh, 0, 'handoff must not multiply in-flight reads')
  detach(); next.dispose()
  f.win.dispatchEvent(new Event(CANONICAL_STORE_EVENT))
  assert.equal(f.handlers.size, 0); assert.equal(f.timers.size, 0)
})
test('consumer replacement cannot detach a new slice and retired providers reject attachment', () => {
  const f = fixture(), s = f.makeService(); f.publish(s)
  const old = linkCanonicalStore(f.inbox, f.env)
  assert.throws(() => s.attach({ id: 'inbox', state: {} }), /already attached/)
  old()
  const replacement = { ...f.inbox }, next = linkCanonicalStore(replacement, f.env)
  old(); assert.equal(s.get('inbox'), replacement)
  next(); f.publish(null); s.dispose()
  assert.throws(() => s.attach({ id: 'inbox' }), /retired/)
  assert.equal(f.handlers.size, 0); assert.equal(f.timers.size, 0)
})
